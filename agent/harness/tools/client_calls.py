# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing
from dataclasses import (
    dataclass,
    field
)

from agent.application.tools.authorization import ToolTurnInterrupted
from agent.application.tools.execution import (
    ClientToolResultEnvelope,
    ToolExecutionAdapter,
    build_client_tool_result,
)
from agent.application.turns.context import (
    ToolInvocation
)
from agent.application.views.contracts import PresentationSink
from agent.domain.tool_policy import (
    RESERVED_HOST_TOOLS,
)
from agent.ports import (
    EffectJournal,
    LocalEffectReconciliationRequired,
    ToolInteractionActivityPort,
)
from agent.ports import (
    McpSessionPort,
    ProtocolCommandError,
)


@dataclass(slots=True)
class ClientToolCallResult:
    """描述一次客户端工具执行结果。"""
    name: str
    arguments: dict[str, typing.Any]
    ok: bool
    text: str
    cost_ms: int = 0
    call_id: str = ""
    fields: dict[str, typing.Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ClientToolCallOutcome:
    """描述客户端工具执行结果和附加上下文。"""

    result: ClientToolCallResult
    additional_context: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """规范化附加文本。"""
        if not isinstance(self.result, ClientToolCallResult):
            raise TypeError(
                "client tool execution must return ClientToolCallResult"
            )
        if not isinstance(self.additional_context, tuple) or any(
            not isinstance(value, str)
            for value in self.additional_context
        ):
            raise TypeError("additional context must be a tuple of strings")
        object.__setattr__(
            self,
            "additional_context",
            tuple(
                text
                for value in self.additional_context
                for text in [value.strip()]
                if text
            ),
        )


def _client_result_envelope(
    *,
    name: str,
    ok: bool,
    fallback_args: typing.Mapping[str, typing.Any],
    fallback_text: str,
    fields: typing.Mapping[str, typing.Any],
) -> ClientToolResultEnvelope:
    """从客户端规范字段显式构建 wire 工具结果信封。"""
    compact_fields = frozenset({"ok", "text", "attachments", "data"})
    envelope_fields = frozenset({
        "ok",
        "tool",
        "source",
        "args",
        "text",
        "attachments",
        "data",
    })
    field_names = set(fields)
    if field_names != compact_fields and field_names != envelope_fields:
        unknown = sorted(field_names.difference(envelope_fields))
        if unknown:
            raise ValueError(
                "client tool result contains unknown fields: "
                + ", ".join(unknown)
            )
        missing = sorted(compact_fields.difference(field_names))
        raise ValueError(
            "client tool result is missing fields: " + ", ".join(missing)
        )
    field_ok = fields.get("ok")
    if not isinstance(field_ok, bool) or field_ok != ok:
        raise ValueError("client tool result ok does not match execution status")
    field_tool = fields.get("tool", name)
    if field_tool != name:
        raise ValueError("client tool result tool does not match invocation")
    if "source" in fields and fields.get("source") != "client":
        raise ValueError("client tool result source must be client")
    args = fields.get("args", fallback_args)
    text = fields.get("text", fallback_text)
    attachments = fields.get("attachments")
    data = fields.get("data")
    if not isinstance(args, dict):
        raise TypeError("client tool result args must be an object")
    if not isinstance(text, str):
        raise TypeError("client tool result text must be a string")
    if not isinstance(attachments, list):
        raise TypeError("client tool result attachments must be a list")
    if not isinstance(data, dict):
        raise TypeError("client tool result data must be an object")
    return build_client_tool_result(
        tool=name,
        ok=ok,
        args=args,
        text=text,
        attachments=attachments,
        data=data,
    )


class ClientToolCallRunner:
    """执行已授权的宿主工具调用并记录副作用。"""

    def __init__(
        self,
        *,
        session: McpSessionPort,
        presentation: PresentationSink,
        tools: list[dict[str, typing.Any]],
        pref_config: dict[str, typing.Any],
        tool_execution: ToolExecutionAdapter,
        activity: ToolInteractionActivityPort,
        effect_journal: EffectJournal,
    ) -> None:
        """绑定工具生命周期端口和持久效果依赖。"""
        self.session = session
        self.presentation = presentation
        self.tools = tools
        self.pref_config = pref_config
        self.tool_execution = tool_execution
        self.activity = activity
        self.effect_journal = effect_journal

    @staticmethod
    def _outcome_payload(outcome: ClientToolCallOutcome) -> dict[str, typing.Any]:
        """把最终可见结果编码为可持久复用的基础结构。"""
        result = outcome.result
        return {
            "name": result.name,
            "arguments": dict(result.arguments),
            "ok": result.ok,
            "text": result.text,
            "cost_ms": result.cost_ms,
            "call_id": result.call_id,
            "fields": dict(result.fields),
            "additional_context": list(outcome.additional_context),
        }

    @staticmethod
    def _outcome_from_payload(payload: dict[str, typing.Any]) -> ClientToolCallOutcome:
        """从本地效果账本恢复最终可见结果。"""
        arguments = payload.get("arguments")
        fields = payload.get("fields")
        contexts = payload.get("additional_context")

        if not isinstance(arguments, dict) or not isinstance(fields, dict):
            raise ValueError("persisted local effect result is invalid")
        if not isinstance(contexts, list) or any(
            not isinstance(value, str) for value in contexts
        ):
            raise ValueError("persisted local effect context is invalid")

        return ClientToolCallOutcome(
            result=ClientToolCallResult(
                name=str(payload.get("name") or ""),
                arguments=arguments,
                ok=bool(payload.get("ok")),
                text=str(payload.get("text") or ""),
                cost_ms=max(0, int(payload.get("cost_ms") or 0)),
                call_id=str(payload.get("call_id") or ""),
                fields=fields,
            ),
            additional_context=tuple(contexts),
        )

    @staticmethod
    def _not_executed_outcome(
        invocation: ToolInvocation,
        *,
        status: str,
        error: BaseException
    ) -> ClientToolCallOutcome:
        """构建本地副作用尚未开始时的确定失败结果。"""
        detail = f"{type(error).__name__}: {error}"
        text = f"{status}: {detail}"
        fields = build_client_tool_result(
            tool=invocation.name,
            ok=False,
            args=invocation.arguments,
            text=text,
            attachments=[],
            data={
                "executed": False,
                "status": status,
                "error": detail,
            },
        )
        return ClientToolCallOutcome(result=ClientToolCallResult(
            name=invocation.name,
            arguments=dict(invocation.arguments),
            ok=False,
            text=text,
            call_id=invocation.call_id,
            fields=fields,
        ))

    async def _execute_allowed_call(
        self,
        invocation: ToolInvocation,
    ) -> ClientToolCallResult:
        """执行已通过前置检查的客户端工具调用。"""
        name = invocation.name
        arguments = dict(invocation.arguments)
        call_id = invocation.call_id
        cost_ms = 0

        try:
            tool_run = await self.tool_execution.execute(
                self.session,
                presentation=self.presentation,
                tools=self.tools,
                invocation=invocation,
                pref_config=self.pref_config,
                enable_progress_notify=True,
            )
            ok = tool_run.ok
            fields = tool_run.fields
            text = tool_run.text
            cost_ms = tool_run.cost_ms


        except (ToolTurnInterrupted, ProtocolCommandError):
            raise
        except Exception as exc:
            text = f"{type(exc).__name__}: {exc}"
            ok = False

            fields = build_client_tool_result(
                tool=name,
                ok=False,
                args=arguments,
                text=text,
                attachments=[],
                data={"error": text},
            )

        envelope = _client_result_envelope(
            name=name,
            ok=ok,
            fallback_args=arguments,
            fallback_text=str(text or ""),
            fields=fields,
        )

        return ClientToolCallResult(
            name=name,
            arguments=dict(envelope["args"]),
            ok=ok,
            text=str(text or ""),
            cost_ms=cost_ms,
            call_id=call_id,
            fields=envelope,
        )

    async def execute(
        self,
        invocation: ToolInvocation,
    ) -> ClientToolCallOutcome:
        """仅处理宿主动态工具，由内核管理前后置事件。"""
        if invocation.name in RESERVED_HOST_TOOLS:
            raise ValueError(f"禁止宿主工具分派 {invocation.name}")
        if invocation.meta and invocation.meta.get("external") is True:
            raise ValueError("外接 MCP 工具必须由内核执行")
        effect = invocation.effect
        if effect is not None:
            try:
                decision = await self.effect_journal.inspect(effect)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                return self._not_executed_outcome(
                    invocation,
                    status="local_effect_journal_unavailable",
                    error=error,
                )
            if decision.action == "reuse":
                return self._outcome_from_payload(decision.result_payload or {})
            if decision.action == "reconcile":
                raise LocalEffectReconciliationRequired(effect.effect_id)
            try:
                decision = await self.effect_journal.begin(effect)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                return self._not_executed_outcome(
                    invocation,
                    status="local_effect_journal_unavailable",
                    error=error,
                )
            if decision.action == "reuse":
                return self._outcome_from_payload(decision.result_payload or {})
            if decision.action == "reconcile":
                raise LocalEffectReconciliationRequired(effect.effect_id)

        try:
            result = await self._execute_allowed_call(invocation)
        except BaseException as error:
            if effect is not None:
                try:
                    await asyncio.shield(self.effect_journal.mark_unknown(effect, error))
                except (asyncio.CancelledError, Exception):
                    pass
            raise

        outcome = ClientToolCallOutcome(result=result)

        if effect is not None:
            persisted_outcome = self._outcome_payload(outcome)
            try:
                await asyncio.shield(self.effect_journal.commit(
                    effect,
                    persisted_outcome,
                ))
            except Exception as error:
                try:
                    await asyncio.shield(self.effect_journal.mark_unknown(
                        effect,
                        error,
                        result_payload=persisted_outcome,
                    ))
                except Exception as storage_error:
                    raise LocalEffectReconciliationRequired(effect.effect_id) from storage_error
                raise LocalEffectReconciliationRequired(effect.effect_id) from error
        return outcome


if __name__ == '__main__':
    pass
