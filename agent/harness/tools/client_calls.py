# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing
from dataclasses import (
    dataclass,
    field,
    replace
)

from agent.application.tools.catalog import (
    find_tool,
    item_meta,
)
from agent.application.tools.authorization import ToolTurnInterrupted
from agent.application.tools.context import (
    NESTED_TOOL_DISPATCH_META_KEY,
    TURN_INTERRUPT_META_KEY,
)
from agent.application.tools.execution import (
    ClientToolResultEnvelope,
    ToolExecutionAdapter,
    ToolExecutionResult,
    build_client_tool_result,
)
from agent.application.turns.context import (
    ToolInvocation,
    TurnContext
)
from agent.application.views.contracts import PresentationSink
from agent.application.views.tool_display import (
    is_two_stage_tool,
    uses_native_tool_view,
)
from agent.application.views.tool_execution import (
    show_tool_result,
    show_tool_start,
)
from agent.ports import (
    EffectJournal,
    LocalEffectReconciliationRequired,
    ToolInteractionActivityPort,
)
from agent.ports import (
    McpSessionPort,
    NestedToolOutput,
    ProtocolCommandError,
)
from agent.ports import (
    OutputControlPort,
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
    nested_output: NestedToolOutput | None = None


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
    """执行单个客户端工具调用并生成本地展示。"""

    def __init__(
        self,
        *,
        session: McpSessionPort,
        output_control: OutputControlPort,
        presentation: PresentationSink,
        tools: list[dict[str, typing.Any]],
        pref_config: dict[str, typing.Any],
        tool_execution: ToolExecutionAdapter,
        activity: ToolInteractionActivityPort,
        effect_journal: EffectJournal,
        patch_preview: typing.Callable[..., dict[str, typing.Any]] | None = None,
        interrupt_turn: typing.Callable[[str], typing.Awaitable[bool]] | None = None,
    ) -> None:
        """绑定工具生命周期端口和持久效果依赖。"""
        self.session = session
        self.output_control = output_control
        self.presentation = presentation
        self.tools = tools
        self.pref_config = pref_config
        self.tool_execution = tool_execution
        self.activity = activity
        self.patch_preview = patch_preview
        self.effect_journal = effect_journal
        self.interrupt_turn = interrupt_turn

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

    def _preview_patch(
        self,
        invocation: ToolInvocation
    ) -> dict[str, typing.Any] | None:
        """在补丁执行前请求只读预览，失败时不影响真实调用。"""
        if self.patch_preview is None:
            return None
        if invocation.turn.permissions.sandbox_mode == "read-only":
            return None

        arguments = invocation.arguments
        patch = str(arguments.get("patch") or "")

        expected_sha256 = arguments.get("expected_sha256")
        if not isinstance(expected_sha256, dict):
            expected_sha256 = None

        try:
            raw = self.patch_preview(
                patch=patch,
                expected_sha256=expected_sha256,
                force=bool(arguments.get("force", False)),
            )
        except (OSError, TypeError, ValueError, UnicodeError, KeyError):
            return None

        if not isinstance(raw, dict) or not bool(raw.get("ok")):
            return None
        data = raw.get("data")
        if not isinstance(data, dict):
            return None
        files = data.get("files")
        delta = data.get("delta")
        changes = delta.get("changes") if isinstance(delta, dict) else None
        if (
            not isinstance(files, list)
            or not isinstance(delta, dict)
            or not isinstance(changes, list)
            or any(not isinstance(item, dict) for item in files)
            or any(not isinstance(item, dict) for item in changes)
            or any(
            not isinstance(item.get("hunks"), list)
            for item in changes
        )
        ):
            return None
        return dict(data)

    async def _execute_allowed_call(
        self,
        invocation: ToolInvocation,
        *,
        use_coding_trace: bool,
        display: bool,
    ) -> ClientToolCallResult:
        """执行已通过前置检查的客户端工具调用。"""
        name = invocation.name
        arguments = dict(invocation.arguments)
        call_id = invocation.call_id
        cost_ms = 0

        nested_output: NestedToolOutput | None = None

        if name == "js_repl":

            async def dispatch_nested_tool(
                tool_name: str,
                tool_arguments: dict[str, typing.Any],
                nested_call_id: str,
            ) -> NestedToolOutput:
                """把嵌套调用接入同一客户端工具生命周期。"""
                return await self._execute_nested_tool(
                    invocation.turn,
                    tool_name=tool_name,
                    arguments=tool_arguments,
                    call_id=nested_call_id,
                )

            runtime_meta = {
                **(invocation.meta or {}),
                NESTED_TOOL_DISPATCH_META_KEY: dispatch_nested_tool,
            }
            if self.interrupt_turn is not None:
                runtime_meta[TURN_INTERRUPT_META_KEY] = self.interrupt_turn

            invocation = replace(
                invocation,
                meta=runtime_meta,
            )

        try:
            patch_preview = (
                self._preview_patch(invocation)
                if name == "apply_patch"
                else None
            )
            if display:
                self.output_control.record_tool_arguments(
                    name,
                    arguments,
                    call_id=call_id,
                )
                if is_two_stage_tool(name):
                    start_kwargs: dict[str, typing.Any] = {
                        "call_id": call_id,
                    }
                    if name == "apply_patch":
                        start_kwargs["patch_preview"] = patch_preview
                    await show_tool_start(
                        self.presentation,
                        name,
                        arguments,
                        **start_kwargs,
                    )

            session_id = arguments.get("session_id")
            terminal_session_id = (
                session_id
                if name == "write_stdin"
                and isinstance(session_id, str)
                and not arguments.get("stdin")
                and arguments.get("control", "none") == "none"
                else ""
            )
            if terminal_session_id:
                await self.activity.terminal_wait_started(call_id, terminal_session_id)
            try:
                tool_run = await self.tool_execution.execute(
                    self.session,
                    presentation=self.presentation,
                    tools=self.tools,
                    invocation=invocation,
                    pref_config=self.pref_config,
                    enable_progress_notify=True,
                )
            finally:
                if terminal_session_id:
                    await self.activity.terminal_wait_completed(call_id, terminal_session_id)

            ok = tool_run.ok
            fields = tool_run.fields
            text = tool_run.text
            cost_ms = tool_run.cost_ms

            nested_output = getattr(tool_run, "nested_output", None)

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


            tool_run = ToolExecutionResult(
                ok=False,
                fields=fields,
                text=text,
                data=fields["data"],
                cost_ms=cost_ms,
                status="failed",
            )

        if display:
            await show_tool_result(
                self.presentation,
                name,
                arguments,
                tool_run,
                ok=ok,
                text=text,
                use_coding_trace=use_coding_trace,
                call_id=call_id,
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
            nested_output=nested_output,
        )

    async def _execute_nested_tool(
        self,
        turn: TurnContext,
        *,
        tool_name: str,
        arguments: dict[str, typing.Any],
        call_id: str,
    ) -> NestedToolOutput:
        """在触发活动和审批前按本轮目录核对嵌套调用。"""
        tool = find_tool(self.tools, tool_name)
        if tool is None or tool.get("name") != tool_name or not call_id.strip():
            raise RuntimeError(f"tool is unavailable in this turn: {tool_name}")
        await self.activity.tool_started(
            call_id,
            "nested",
            name=tool_name,
        )
        try:
            outcome = await self.execute(
                ToolInvocation(
                    turn=turn,
                    call_id=call_id,
                    name=tool_name,
                    arguments=arguments,
                    meta=item_meta(tool),
                ),
                use_coding_trace=uses_native_tool_view(tool_name),
                display=False,
            )
        finally:
            await self.activity.tool_completed(
                call_id,
                "nested",
                name=tool_name,
            )
        result = outcome.result
        if result.nested_output is None:
            raise RuntimeError(result.text or f"nested {tool_name} call failed")
        return result.nested_output

    async def execute(
        self,
        invocation: ToolInvocation,
        *,
        use_coding_trace: bool,
        display: bool = True,
    ) -> ClientToolCallOutcome:
        """仅处理宿主动态工具，由内核管理前后置事件。"""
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
            result = await self._execute_allowed_call(
                invocation, use_coding_trace=use_coding_trace, display=display,
            )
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
