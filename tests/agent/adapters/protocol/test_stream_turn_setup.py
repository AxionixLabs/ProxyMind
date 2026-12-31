# -*- coding: utf-8 -*-

from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest

from agent.ports import (
    OutputSession,
    OutputSurfaceContext,
    PassiveOutputActivity,
)
from agent.application.config.skills import SkillSpec
from agent.application.turns.context import (
    AgentContext,
    TurnContext,
)
from agent.application.turns.execution import TurnExecution
from agent.adapters.protocol import turn_setup
from agent.domain.policies import preset_permissions


def _output_session(context: OutputSurfaceContext) -> OutputSession:
    """构造不启用 Hook 展示适配的输出会话。"""
    return OutputSession(
        context=context,
        control=Mock(),
        activity=PassiveOutputActivity(),
        content=Mock(),
        presentation=Mock(),
    )


class _SessionContext:
    """实现 TurnSessionContextPort 的测试替身。"""

    def __init__(self, snapshot: dict | None = None) -> None:
        self.capture_mock = Mock(return_value=snapshot)

    @property
    def animate(self) -> bool:
        return False

    @property
    def workspace_root(self) -> str:
        return "."

    @property
    def hook_startup_warnings(self) -> tuple[str, ...]:
        return ()


    def capture_environment(self, **kwargs) -> dict | None:
        return self.capture_mock(**kwargs)


def _execution(*, session_context=None) -> TurnExecution:
    """构造具有固定请求上下文的根轮次。"""
    if session_context is None:
        session_context = _SessionContext()
    context = TurnContext.create(
        agent=AgentContext.root("sid_test"),
        cid="cid_test",
        sid="sid_test",
        source="test",
        pref_config={"primary": {"model": "test-model"}},
        cwd=".",
        permissions=preset_permissions("auto"),
        session_context=session_context,
        output_record_path="output.jsonl",
        turn_id="turn_test",
    )
    return TurnExecution(
        context=context,
        message="hello",
        metadata={"origin": "test"},
        additional_context=("project context",),
        system_message="system context",
    )


@pytest.mark.anyio
async def test_input_binds_only_enabled_plain_skill_references(tmp_path):
    runtime = Mock(server_url=None)
    runtime.skill_catalog = AsyncMock(return_value=tuple(
        SkillSpec(name, "example", "project", tmp_path / name, tmp_path / name / "SKILL.md")
        for name in ("review", "off", "linked", "file", "home", "inside")
    ))
    runtime.skill_settings.return_value = {"disabled": ["off"]}
    client = Mock()
    context = _execution().context
    message = "$review and $review $off @file $HOME $inside-long [$linked](app://id)"
    items = await turn_setup.bound_inputs(runtime, client, context, message, (
        {"filename": "note", "data_url": "data:text/plain;base64,JGluc2lkZQ=="},
    ))
    assert items == [
        {"type": "text", "text": message},
        {"type": "text", "text": "note\n$inside"},
        {"type": "skill", "name": "review", "path": str(tmp_path / "review" / "SKILL.md")},
    ]
    runtime.skill_catalog.assert_awaited_once_with(client, context.cwd)
    runtime.skill_catalog.reset_mock()
    plain = "echo $HOME, $PATH: $1, $200.00, @file, [$linked](app://id)"
    assert await turn_setup.bound_inputs(runtime, client, context, plain, ()) == [{"type": "text", "text": plain}]
    runtime.skill_catalog.assert_not_awaited()


def _exec_env_snapshot() -> dict:
    """构造固定且完整的客户端环境快照。"""
    return {
        "snapshot_id": "envsnap_test_snapshot",
        "source": "client",
        "captured_at": "2026-08-29T12:00:00Z",
        "environment_id": "local",
        "cwd": "D:\\Projects\\SampleApp",
        "status": "available",
        "status_detail": None,
        "shell": {
            "name": "powershell",
            "syntax": "powershell",
            "executable": "pwsh.exe",
            "prefix": ["pwsh.exe", "-Command"],
            "source": None,
        },
        "workspace": {
            "root": "D:\\Projects\\SampleApp",
            "allowed_roots": [],
            "source": "client",
        },
        "tools": {},
        "providers": {},
        "extensions": {},
    }


def _session_context(
    *,
    environment_snapshot: dict | None = None,
) -> _SessionContext:
    """构造准备阶段需要的会话上下文能力。"""
    return _SessionContext(
        environment_snapshot or _exec_env_snapshot(),
    )


def test_prepare_stream_turn_binds_callbacks_without_mutating_options() -> None:
    session_factory = Mock(side_effect=lambda _path, *, context, animate: (
        _output_session(context)
    ))
    input_context = Mock()
    input_event = Mock()
    execution = _execution()
    options = {
        "exec_env": _exec_env_snapshot(),
        "session_factory": session_factory,
        "on_turn_input_context": input_context,
        "on_turn_input_event": input_event,
        "extras": {"trace": "preserved"},
    }

    prepared = turn_setup.prepare_stream_turn(
        execution,
        options,
    )

    assert options["session_factory"] is session_factory
    assert prepared.output_session.context.cid == "cid_test"
    assert prepared.output_session.context.sid == "sid_test"
    assert prepared.output_session.context.turn_id == "turn_test"
    assert prepared.output_session.context.agent_id == "root"
    assert prepared.output_session.context.surface_id.startswith("surface_")
    assert prepared.callbacks.input_event is input_event
    input_context.assert_called_once_with(execution.context)
    session_factory.assert_called_once_with(
        "output.jsonl",
        context=prepared.output_session.context,
        animate=False,
    )


def test_prepare_stream_turn_resolves_missing_request_capabilities() -> None:
    session_factory = Mock(side_effect=lambda _path, *, context, animate: (
        _output_session(context)
    ))
    snapshot = _exec_env_snapshot()
    session_context = _session_context(
        environment_snapshot=snapshot,
    )

    prepared = turn_setup.prepare_stream_turn(
        _execution(session_context=session_context),
        {"session_factory": session_factory},
    )

    assert prepared.callbacks.input_context is None
    session_context.capture_mock.assert_not_called()


def test_prepare_stream_turn_rejects_missing_session_factory() -> None:
    with pytest.raises(
        RuntimeError,
        match="stream output session factory is required",
    ):
        turn_setup.prepare_stream_turn(
            _execution(),
            {
                "exec_env": _exec_env_snapshot(),
            },
        )


def test_prepare_stream_turn_rejects_non_callable_callback() -> None:
    session_factory = Mock()

    with pytest.raises(
        TypeError,
        match="on_turn_input_event must be callable",
    ):
        turn_setup.prepare_stream_turn(
            _execution(),
            {
                "exec_env": _exec_env_snapshot(),
                "on_turn_input_event": "invalid",
            },
            session_factory=session_factory,
        )
    session_factory.assert_not_called()
