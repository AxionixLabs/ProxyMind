# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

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
from agent.protocol.json_value import ThawedJsonValue
from protocol.schema.identifiers import short_uid

Callback = typing.Callable[..., typing.Any]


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
    skills: ThawedJsonValue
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

    skills = options.get("skills")
    if skills is None and isinstance(session_context, TurnSessionContextPort):
        skills = session_context.skills_payload()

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
        skills=skills,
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
