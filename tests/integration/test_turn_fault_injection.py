"""验证本地轮次、中断、输入回执与持久化门禁的故障窗口。"""

import asyncio
from unittest.mock import (
    AsyncMock,
    Mock,
)
from types import SimpleNamespace

import pytest

from agent.application.turns.run_result import RunResult
from agent.composition import open_turn_application
from agent.ports import RunRecoveryRequired
from agent.protocol import (
    SubmitTurnCommand,
    TurnCoordinates,
)
from frontends.tui.core.queued import TuiSubmission
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.session.turn_input import TuiTurnInputControl
from protocol.schema.stream_events import MarkerEvent
from agent.ports.conversation import (
    ConfirmedTurn,
    LocalSessionsPort,
)


class _Attachments:
    """提供场景测试所需的空附件状态。"""

    def has_pending_attachments(self) -> bool:
        return False

    def consume_pending_attachments(self) -> list[dict[str, str]]:
        return []

    def replace_pending_attachments(
        self,
        items: tuple[dict[str, str], ...],
    ) -> None:
        return None

    def pending_attachments_snapshot(self) -> tuple[dict[str, str], ...]:
        return ()


class _SessionState:
    """提供场景测试所需的空 prompt extras 状态。"""

    def consume_pending_prompt_extras(self) -> dict[str, str]:
        return {}

    def replace_pending_prompt_extras(
        self,
        extras: dict[str, str],
    ) -> None:
        return None


class _Controller:
    """提供输入控制器捕获附件所需的应用边界。"""

    def __init__(self) -> None:
        self.attach = _Attachments()


def _durable_command(
    *,
    session_id: str,
    run_id: str,
    turn_id: str,
) -> SubmitTurnCommand:
    """构造带本地轮次坐标的持久化测试命令。"""
    return SubmitTurnCommand.create(
        session_id=session_id,
        run_id=run_id,
        command_id=f"command-{run_id}",
        idempotency_key=f"intent-{run_id}",
        message=run_id,
        coordinates=TurnCoordinates("cid-test", "sid-test", turn_id),
    )


@pytest.mark.runtime_p0
@pytest.mark.runtime_fault
@pytest.mark.anyio
@pytest.mark.parametrize("phase", ["preparing", "running", "continuation"])
@pytest.mark.parametrize("delivery", ["accepted", "rejected", "unknown", "lost", "blocked"])
@pytest.mark.parametrize("queue_only", [False, True])
async def test_production_interrupt_matrix_preserves_gate_and_input_ownership(phase, delivery, queue_only):
    runtime = TuiRuntime()
    sessions = Mock(spec=LocalSessionsPort)
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def send(cid, sid, turn_id, value):
        assert (cid, sid, turn_id) == ("c", "s", "first")
        started.set()
        if delivery == "blocked":
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        if delivery == "lost":
            raise TimeoutError("receipt lost")
        return {"accepted": True, "rejected": False, "unknown": None}[delivery]

    sessions.steer = AsyncMock(side_effect=send)
    control = TuiTurnInputControl(
        _Controller(), runtime, _SessionState(), cid="c", sid="s", turn_id="first", protocol_client=sessions,
    )
    cancel = Mock()
    control.bind_local_execution(cancel)
    sent = phase != "preparing" and not queue_only
    try:
        if phase != "preparing":
            control.handle_event(MarkerEvent(type="turn.started", turn_id="first"))
        item = TuiSubmission(value="next", editable_text="next", paste_store={}, client_message_id="id")
        assert control.submit(item, queue_only)
        if sent:
            await asyncio.wait_for(started.wait(), 1)
        if phase == "continuation":
            control.handle_stream_end("settled")
            control.activate(SimpleNamespace(cid="c", sid="s", turn_id="second"))
            control.handle_event(MarkerEvent(type="turn.started", turn_id="second"))
        assert control.request_interrupt()
        assert control.request_interrupt()
        cancel.assert_called_once_with()
        await control.close()
        assert sessions.steer.await_count == int(sent)
        assert cancelled.is_set() == (sent and delivery == "blocked")
        uncertain = sent and delivery in {"unknown", "lost", "blocked"}
        assert runtime.uncertain_steers_active == uncertain
        assert runtime.submissions.queued_messages.active == queue_only
        assert runtime.submissions.rejected_steers.active == (
            not queue_only and (not sent or delivery == "rejected")
        )
        if uncertain:
            assert runtime.submissions.rollback_queued_input()
            assert runtime.screen.input.buffer.text == "next"
        if sent and delivery == "accepted":
            assert runtime.document.blocks[-1].prompt == "next"
    finally:
        await control.close()
        await runtime.close()


@pytest.mark.runtime_p0
@pytest.mark.runtime_fault
@pytest.mark.anyio
async def test_durable_gate_waits_for_terminal_then_dispatches_fifo(
    tmp_path,
) -> None:
    """验证响应丢失后终态快照是下一轮派发的唯一开门事实。"""
    accepted = []
    application = open_turn_application(tmp_path / "runtime.db")
    session_id = "session-durable-fault"
    first = _durable_command(
        session_id=session_id,
        run_id="run-first",
        turn_id="turn-1",
    )
    second = _durable_command(
        session_id=session_id,
        run_id="run-second",
        turn_id="turn-2",
    )
    third = _durable_command(
        session_id=session_id,
        run_id="run-third",
        turn_id="turn-3",
    )

    async def response_lost(_command: SubmitTurnCommand) -> RunResult:
        accepted.append(_command.run_id)
        raise TimeoutError("Turn response was lost after acceptance")

    with pytest.raises(TimeoutError):
        await application.submit(first, response_lost)

    dispatched: list[str] = []

    async def complete_local(command: SubmitTurnCommand) -> RunResult:
        turn_id = (
            "turn-2" if command.run_id == "run-second" else "turn-3"
        )
        dispatched.append(command.run_id)
        return RunResult(status="completed", assistant_text=turn_id)

    with pytest.raises(RunRecoveryRequired):
        await application.submit(second, complete_local)
    with pytest.raises(RunRecoveryRequired):
        await application.submit(third, complete_local)
    assert dispatched == []
    assert accepted == ["run-first"]

    sessions = AsyncMock()
    sessions.reconcile_turn.return_value = None
    pending = await application.reconcile_local_session(session_id, sessions)
    assert [snapshot.command.run_id for snapshot in pending.pending] == [
        "run-first",
    ]
    assert dispatched == []

    assert first.coordinates is not None
    sessions.reconcile_turn.return_value = ConfirmedTurn(first.coordinates, "interrupted")
    settled = await application.reconcile_local_session(session_id, sessions)
    assert settled.pending == ()

    await application.submit(second, complete_local)
    await application.submit(third, complete_local)
    await application.close()

    assert dispatched == ["run-second", "run-third"]
    assert accepted == ["run-first"]
