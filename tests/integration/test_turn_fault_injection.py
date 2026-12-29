"""验证本地轮次、中断、输入回执与持久化门禁的故障窗口。"""

import asyncio
from dataclasses import replace
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)
from types import SimpleNamespace

import pytest

from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_sessions import (
    NativeSessions,
    ThreadBinding,
)
from agent.application.turns.run_result import RunResult
from agent.composition import open_turn_application
from agent.ports import RunRecoveryRequired
from agent.protocol import (
    SubmitTurnCommand,
    TurnCoordinates,
)
from frontends.tui.core.queued import TuiSubmission
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.session.loop import _restore_recovery_commands
from frontends.tui.session.turn_input import TuiTurnInputControl
from infrastructure.persistence.transcripts import (
    TranscriptReader,
    TranscriptWriter,
)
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


@pytest.mark.anyio
@pytest.mark.parametrize("already_written", [False, True])
async def test_disconnect_recovers_one_final_answer_before_unlocking(tmp_path, already_written):
    sdk = pytest.importorskip("agent_runtime")
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    application = open_turn_application(tmp_path / "runtime.db")
    command = _durable_command(session_id="session", run_id="run", turn_id="turn")
    coordinates = command.coordinates
    assert coordinates is not None
    tid = "native-thread"
    ThreadBinding(tmp_path, "", coordinates.cid, coordinates.sid).resolve(tid)
    with sdk.ReceiptStore(str(tmp_path / "receipts.sqlite3")) as store:
        key = ("turn", tid, coordinates.turn_id)
        store.claim(key, {})
        store.record(key, "accepted", "native-turn", {})
    path = tmp_path / "session.jsonl"
    writer = TranscriptWriter(path, session_id=coordinates.sid, turn_id=coordinates.turn_id)
    writer.open()
    if already_written:
        writer.append("message.created", actor="assistant", payload={"content": "done", "item_id": "reply"})
    writer.append("turn.reconciliation_required", actor="system")
    writer.close()
    history = Mock()
    history.read_transcript.side_effect = lambda sid: TranscriptReader(path).read()
    sessions = NativeSessions(NativeRuntime(tmp_path / "runtime", tmp_path), history, str, TranscriptWriter, lambda sid: str(path))
    client = AsyncMock()
    turn = api.Turn.model_validate({
        "id": "native-turn", "status": "completed", "items": [
            {"id": "progress", "type": "agentMessage", "phase": "commentary", "text": "progress"},
            {"id": "reply", "type": "agentMessage", "phase": "final_answer", "text": "done"},
        ],
    })

    async def disconnect(_command):
        return RunResult(status="reconciliation_required")

    try:
        await application.submit(command, disconnect)
        with patch.object(NativeRuntime, "configure"), patch.object(sdk, "AsyncAgentRuntimeClient") as create:
            create.return_value.__aenter__.return_value = client
            client.reconcile_turn.return_value = turn.model_copy(update={"id": "different"})
            mismatch = await application.reconcile_local_session(command.session_id, sessions)
            assert mismatch.pending and not mismatch.confirmed_turns
            client.reconcile_turn.return_value = turn
            unwritable = replace(sessions, writer=Mock())
            missing = await application.reconcile_local_session(command.session_id, unwritable)
            assert missing.pending and not missing.confirmed_turns
            result = await application.reconcile_local_session(command.session_id, sessions)
            assert not result.pending
            assert result.confirmed_turns == (ConfirmedTurn(coordinates, "completed", "" if already_written else "done"),)
            host = Mock()
            runtime = Mock(terminal_width=80, hyperlinks_enabled=False)
            _restore_recovery_commands(host, runtime, Mock(), result)
            host.conversation.confirm_recovery.assert_called_once_with(result.confirmed_turns[0])
            assert runtime.queue_background_block.call_count == int(not already_written)
            assert await sessions.reconcile_turn(coordinates) == ConfirmedTurn(coordinates, "completed")
            assert client.reconcile_turn.await_count == 3
            client.submit_once.assert_not_called()
        events = TranscriptReader(path).read()
        assert events[-1].event == "turn.completed"
        assert [e.payload["content"] for e in events if e.actor == "assistant"] == ["done"]
    finally:
        await application.close()


@pytest.mark.anyio
@pytest.mark.parametrize("text", ["", "inspect"])
async def test_steering_preserves_bound_attachment_and_leaves_new_draft_alone(tmp_path, text):
    runtime = TuiRuntime()
    sessions = NativeSessions(NativeRuntime(tmp_path / "runtime", tmp_path), Mock(), str, Mock(), str)
    received = asyncio.Event()

    async def send(value):
        received.set()
        return True

    submit = AsyncMock(side_effect=send)
    sessions.controls[("c", "s", "turn")] = submit
    controller = Mock()
    control = TuiTurnInputControl(
        controller, runtime, _SessionState(), cid="c", sid="s", turn_id="turn", protocol_client=sessions,
    )
    try:
        control.handle_event(MarkerEvent(type="turn.started", turn_id="turn"))
        image = {"filename": "capture.png"}
        assert control.submit(TuiSubmission(
            value=text, editable_text=text, paste_store={}, attachments=(image,), payload_bound=True,
        ), False)
        await asyncio.wait_for(received.wait(), 1)
        submit.assert_awaited_once()
        value = submit.await_args.args[0]
        assert value.text == text and value.attachments == (image,)
        controller.attach.consume_pending_attachments.assert_not_called()
    finally:
        await control.close()
