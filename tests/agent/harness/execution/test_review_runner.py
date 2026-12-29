# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest

import main as application_composition
from agent.application.turns.reviews import create_review_command
from agent.application.turns.run_result import RunResult
from agent.ports.presentation import (
    ApplicationSink,
    ApplicationView,
    Viewport,
)
from protocol.schema.review import ReviewCustomTarget

CID = "cid_demo_12345678"
SID = "sid_demo_x_abcdef"
TURN_ID = "turn_review_harness_01"


class _ApplicationSink(ApplicationSink):
    """记录 harness 交付的应用视图。"""

    def __init__(self) -> None:
        self.views: list[ApplicationView] = []

    @property
    def viewport(self) -> Viewport:
        return Viewport(width=100, height=30)

    def emit(self, view: ApplicationView) -> None:
        self.views.append(view)


class _Lifecycle:
    """记录 Review 前台生命周期的调用顺序。"""

    def __init__(self, application: ApplicationSink) -> None:
        self.application = application
        self.animate = True
        self.actions: list[str] = []

    def begin_terminal_progress(self) -> None:
        self.actions.append("begin")

    def end_terminal_progress(self) -> None:
        self.actions.append("end")

    async def start_animation(self) -> None:
        self.actions.append("start_animation")

    def emit_worked_footer(self, elapsed_seconds: float) -> None:
        _ = elapsed_seconds
        self.actions.append("worked")

    async def stop_animation(self) -> None:
        self.actions.append("stop_animation")

    async def await_cleanup(self, awaitable) -> None:
        await awaitable


def _command(session_mode="existing"):
    return create_review_command(
        session_mode=session_mode,
        local_session_id="review_harness_session",
        cid=CID,
        sid=SID,
        turn_id=TURN_ID,
        target=ReviewCustomTarget("Focus on lifecycle correctness."),
        environment_snapshot={"PATH": "D:/tools"},
    )


@pytest.mark.anyio
async def test_composition_binds_review_runner_dependencies(monkeypatch) -> None:
    """证明 TUI 可从普通根轮次绑定对象调用完整 Review 用例。"""
    run_review_turn = AsyncMock(return_value=RunResult(status="completed"))
    monkeypatch.setattr(
        application_composition,
        "run_root_turn",
        run_review_turn,
    )
    conversation = SimpleNamespace(transcript_factory=Mock(), history=Mock())
    lifecycle = _Lifecycle(_ApplicationSink())
    controller = SimpleNamespace(
        local_sessions=Mock(),
        terminals=Mock(),
        features=application_composition.FeatureSettings(),
        agent_settings=application_composition.AgentSettings(),
        elicitation=None,
        conversation=conversation,
        approval_coordinator=object(),
        workspace_runtime=SimpleNamespace(execution_policy=object(), coding=Mock()),
        execution=object(),
        turn_foreground_lifecycle=lifecycle,
        frontend=SimpleNamespace(session_factory=Mock()),
    )
    command = _command()

    runner = application_composition.BoundRootTurnRunner()
    await runner.review(
        controller,
        {"primary": {"model": "test-model"}},
        request=command.request,
        environment_snapshot=command.environment_snapshot_value(),
        hint="current changes",
    )

    assert run_review_turn.await_args.args == (
        conversation,
        {"primary": {"model": "test-model"}},
    )
    kwargs = run_review_turn.await_args.kwargs
    assert kwargs["kernel"].review
    assert kwargs["kernel"].review_request is command.request
    assert kwargs["kernel"].tool_execution is None
    assert kwargs["kernel"].effect_journal is None
    assert kwargs["kernel"].runtime is controller.local_sessions.runtime
    assert kwargs["kernel"].terminals is controller.terminals
    assert kwargs["permissions"].sandbox_mode == "read-only"
    assert kwargs["permissions"].approval_policy == "never"
    assert kwargs["turn_id"] == command.request.turn_id
    assert "current changes" in kwargs["message"]
    assert "protocol_client" not in kwargs
    assert run_review_turn.await_args.kwargs["execution_runtime"] is (
        controller.execution
    )
    assert run_review_turn.await_args.kwargs["lifecycle"] is lifecycle
