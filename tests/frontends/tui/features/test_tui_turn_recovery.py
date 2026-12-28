# -*- coding: utf-8 -*-

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import Mock

import pytest

from agent.application.turns.commands import SessionRecoveryResult
from agent.application.turns.reviews import create_review_command
from agent.application.turns.run_result import RunResult
from agent.domain import RecoveryAction
from agent.domain import RunStatus
from agent.ports.conversation import LocalSessionsPort
from agent.ports import RunSnapshot
from agent.protocol import (
    ModelStreamRequest,
    SubmitTurnCommand,
)
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.session import loop as session_loop
from protocol.schema.review import (
    ClientReviewWorkspace,
    ReviewCustomTarget,
)
from protocol.schema.stream_events import TurnCompletedEvent


def _review_tools():
    """返回恢复测试使用的冻结只读工具目录。"""
    return tuple({
        "name": name,
        "description": f"Run the frozen read-only {name} tool.",
        "inputSchema": {"type": "object"},
        "annotations": {"readOnlyHint": True},
    } for name in ("exec_command", "write_stdin"))


class _RecoveryRuntime:
    """记录恢复观察产生的 Runtime 调用。"""

    def __init__(self) -> None:
        self.set_turn_start_pending = Mock()
        self.append_submitted_query = Mock(return_value=True)
        self.consume_exit_request = Mock(return_value=None)
        self.begin_recovery_gate = Mock()
        self.finish_recovery_gate = Mock()
        self.queue_background_block = Mock()


@pytest.mark.anyio
async def test_permanent_delivery_failure_does_not_start_automatic_attach(monkeypatch):
    wait = AsyncMock(return_value="stop")
    monkeypatch.setattr(session_loop, "_wait_for_recovery_action", wait)
    application = SimpleNamespace(reconcile_local_session=AsyncMock())
    runtime = _RecoveryRuntime()
    assert await session_loop._await_durable_session_recovery(
        SimpleNamespace(lifecycle=SimpleNamespace(stop_event=asyncio.Event())), runtime,
        SimpleNamespace(recovery_retryable=False), SimpleNamespace(emit=Mock()), application,
        AsyncMock(spec=LocalSessionsPort), session_id="session-failed-delivery",
    ) is False
    application.reconcile_local_session.assert_not_awaited()
    assert wait.await_args.kwargs["timeout"] is None


@pytest.mark.anyio
async def test_queued_review_recovery_redispatches_exact_frozen_command(
    monkeypatch,
) -> None:
    """确保网络前退出后由原 Review Command 继续执行。"""
    command = create_review_command(
        session_mode="existing",
        local_session_id="tui_review_session_0001",
        cid="cid_demo_12345678",
        sid="sid_demo_x_abcdef",
        turn_id="turn_review_01",
        target=ReviewCustomTarget("Focus on lifecycle correctness."),
        workspace=ClientReviewWorkspace.create(),
        pref_config={},
        environment_snapshot=None,
        tools=_review_tools(),
    )
    pending = RunSnapshot(
        command=command,
        status=RunStatus.QUEUED,
        sequence=1,
        snapshot_version=1,
        effect_id="",
        effect_status="",
        recovery_action=RecoveryAction.REDISPATCH,
        updated_at="2026-09-08T00:00:00Z",
    )
    reconcile = AsyncMock(side_effect=(
        SessionRecoveryResult(
            pending=(pending,),
            restore_commands=(),
            resolved_run_ids=(),
            redispatch_reviews=(command,),
        ),
        SessionRecoveryResult((), (), ()),
    ))
    turn_application = SimpleNamespace(reconcile_local_session=reconcile)
    execute_review = AsyncMock(return_value=session_loop._TurnExecutionOutcome(
        settled=True,
        exit_requested=False,
    ))
    monkeypatch.setattr(
        session_loop,
        "_execute_tui_review_command",
        execute_review,
    )
    runtime = _RecoveryRuntime()
    host = SimpleNamespace(
        lifecycle=SimpleNamespace(stop_event=asyncio.Event()),
    )
    protocol_client = AsyncMock()

    ready = await session_loop._await_durable_session_recovery(
        host,
        runtime,
        SimpleNamespace(recovery_retryable=True),
        SimpleNamespace(emit=Mock()),
        turn_application,
        protocol_client,
        session_id=command.session_id,
        review_turn_runner=AsyncMock(),
    )

    assert ready is True
    execute_review.assert_awaited_once()
    assert execute_review.await_args.args[5] == command
    assert execute_review.await_args.kwargs["hint"] == (
        "Focus on lifecycle correctness."
    )
    assert reconcile.await_count == 2


def test_runtime_appends_submitted_query_and_payload_in_one_boundary() -> None:
    """确保原始输入和冻结结构化载荷绑定到同一个 Turn。"""
    runtime = TuiRuntime()

    assert runtime.append_submitted_query(
        "submitted request",
        "turn_tui_recovery_0001",
        attachments=({"filename": "input.txt", "content": "frozen"},),
        extras={"source": "recovery-test"},
    )

    block = runtime.document.blocks[-1]
    assert block.turn_id == "turn_tui_recovery_0001"
    assert block.prompt == "submitted request"
    assert block.attachments == (
        {"filename": "input.txt", "content": "frozen"},
    )
    assert block.extras == {"source": "recovery-test"}
