# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import base64
import typing
from dataclasses import dataclass

from agent.application.turns.execution import TurnExecution
from agent.harness.hooks.presentation import HookPresentationAdapter
from agent.harness.hooks.scope import HookExecutionScope
from agent.ports import (
    OutputSession,
    OutputSessionFactory,
    OutputSurfaceContext,
)
from agent.ports import TurnSessionContextPort
from agent.protocol import ReviewIntent
from agent.protocol.json_value import ThawedJsonValue
from protocol.schema.identifiers import short_uid
from protocol.schema.review import (
    ReviewBaseBranchTarget,
    ReviewCommitTarget,
    ReviewCustomTarget,
    parse_review_target,
)

Callback = typing.Callable[..., typing.Any]


def review_target(request: ReviewIntent) -> dict[str, ThawedJsonValue]:
    """把审查意图转换为内核的目标类型，优先使用冻结的分支基线。"""
    target = parse_review_target(request.to_dict()["target"])
    if isinstance(target, ReviewBaseBranchTarget):
        return {"type": "baseBranch", "branch": target.merge_base_sha or target.branch}
    if isinstance(target, ReviewCommitTarget):
        return {"type": "commit", "sha": target.sha, "title": target.title}
    if isinstance(target, ReviewCustomTarget):
        return {"type": "custom", "instructions": target.instructions}
    return {"type": "uncommittedChanges"}


def turn_inputs(execution: TurnExecution) -> list[dict[str, ThawedJsonValue]]:
    """将冻结的用户内容、图片和文本文件转换为内核输入。"""
    items: list[dict[str, ThawedJsonValue]] = [{"type": "text", "text": execution.message}]
    for file in execution.input_payload.get("attachments", ()):
        data = file.get("data_url")
        if not isinstance(data, str) or ";base64," not in data:
            raise ValueError("无效的附件")
        if data.startswith("data:image/"):
            items.append({"type": "image", "url": data})
        else:
            try:
                text = base64.b64decode(data.split(",", 1)[1], validate=True).decode("utf-8")
            except ValueError as exc:
                raise ValueError("请使用图片或 UTF-8 文本附件") from exc
            items.append({"type": "text", "text": f"{file.get('filename')}\n{text}"})
    return items


@dataclass(frozen=True, slots=True)
class StreamTurnCallbacks:
    """保存单轮流式执行使用的可选生命周期回调。"""

    input_context: Callback | None = None
    input_event: Callback | None = None
    stream_end: Callback | None = None
    interrupted: Callback | None = None

    @classmethod
    def from_options(
        cls,
        options: typing.Mapping[str, typing.Any],
    ) -> "StreamTurnCallbacks":
        """读取并校验生命周期回调。"""
        return cls(
            input_context=_optional_callback(
                options.get("on_turn_input_context", None),
                name="on_turn_input_context",
            ),
            input_event=_optional_callback(
                options.get("on_turn_input_event", None),
                name="on_turn_input_event",
            ),
            stream_end=_optional_callback(
                options.get("on_turn_stream_end", None),
                name="on_turn_stream_end",
            ),
            interrupted=_optional_callback(
                options.get("on_turn_interrupted", None),
                name="on_turn_interrupted",
            ),
        )


@dataclass(frozen=True, slots=True)
class PreparedStreamTurn:
    """固定本轮输出、回调和已解析技能。"""

    hook_scope: HookExecutionScope
    callbacks: StreamTurnCallbacks
    output_session: OutputSession


def prepare_stream_turn(
    execution: TurnExecution,
    options: typing.Mapping[str, typing.Any],
    *,
    session_factory: OutputSessionFactory | None = None,
) -> PreparedStreamTurn:
    """解析并固定一次流式模型执行所需的输入与输出边界。"""
    callbacks = StreamTurnCallbacks.from_options(options)

    if not isinstance(execution, TurnExecution):
        raise TypeError("turn_execution is required")

    context = execution.context
    hook_scope = execution.hook_scope
    session_context = context.session_context
    if context.agent.depth == 0 and not isinstance(
        session_context,
        TurnSessionContextPort,
    ):
        raise RuntimeError("turn session context is required")

    if callbacks.input_context is not None:
        callbacks.input_context(context)


    session_factory_value = options.get("session_factory")
    if session_factory_value is None:
        session_factory_value = session_factory
    session_factory = _resolve_output_session_factory(session_factory_value)

    surface_context = OutputSurfaceContext(
        surface_id=f"surface_{short_uid(20)}",
        cid=context.cid,
        sid=context.sid,
        turn_id=context.turn_id,
        agent_id=context.agent.agent_id,
    )
    output_session = session_factory(
        context.output_record_path,
        context=surface_context,
        animate=(
            session_context.animate
            if isinstance(session_context, TurnSessionContextPort)
            else True
        ),
    )
    if not isinstance(output_session, OutputSession):
        raise TypeError("session_factory must return OutputSession")
    if output_session.context != surface_context:
        raise ValueError("output session context does not match turn scope")
    if output_session.show_hook_lifecycle:
        hook_scope = hook_scope.with_default_status_port(
            HookPresentationAdapter(output_session.presentation)
        )

    return PreparedStreamTurn(
        hook_scope=hook_scope,
        callbacks=callbacks,
        output_session=output_session,
    )


def _optional_callback(
    value: typing.Any,
    *,
    name: str,
) -> Callback | None:
    """校验可选回调并返回可调用边界。"""
    if value is None:
        return None
    if not callable(value):
        raise TypeError(f"{name} must be callable")
    return value


def _resolve_output_session_factory(value: typing.Any) -> OutputSessionFactory:
    """解析单轮输出工厂并校验传入值。"""
    if value is None:
        raise RuntimeError("stream output session factory is required")
    if not callable(value):
        raise TypeError("session_factory must be callable")
    return value


if __name__ == '__main__':
    pass
