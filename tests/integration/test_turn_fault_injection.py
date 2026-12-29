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

from agent.adapters.protocol.native import (
    NativeKernel,
    NativeOutput,
)
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_history import recorded_turn
from agent.adapters.protocol.native_sessions import (
    NativeSessions,
    ThreadBinding,
)
from agent.adapters.protocol.turn_setup import bind_turn_input
from agent.application.turns.run_result import RunResult
from agent.composition import open_turn_application
from agent.ports import RunRecoveryRequired
from agent.protocol import (
    SubmitTurnCommand,
    TurnCoordinates,
)
from agent.protocol.commands import SteerTurnInput
from frontends.tui.core.queued import TuiSubmission
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.session.loop import _restore_recovery_commands
from frontends.tui.session.turn_input import TuiTurnInputControl
from infrastructure.persistence.transcripts import (
    TranscriptReader,
    TranscriptWriter,
)
from protocol.schema.stream_events import (
    MarkerEvent,
    TurnInputAcceptedEvent,
)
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
@pytest.mark.parametrize("delivery", ["accepted", "queued", "rejected", "unknown", "lost", "blocked"])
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
        if delivery == "accepted":
            control.handle_event(TurnInputAcceptedEvent(
                type="turn.input.accepted", turn_id=turn_id, client_message_id=value.client_message_id,
            ))
        return {"accepted": True, "queued": True, "rejected": False, "unknown": None}[delivery]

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
        uncertain = sent and delivery in {"queued", "unknown", "lost", "blocked"}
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
async def test_interrupt_after_completion_still_verifies_pending_steer(tmp_path):
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    errors = pytest.importorskip("agent_runtime.errors")
    sessions = NativeSessions(NativeRuntime(tmp_path / "runtime", tmp_path), Mock(), str, Mock(), str)
    kernel = NativeKernel(sessions.runtime, sessions.history, sessions=sessions)
    client = Mock()
    client.request = AsyncMock(return_value=api.TurnSteerResponse(turn_id="physical"))
    client.turn_interrupt = AsyncMock(side_effect=errors.InvalidRequestError(-32600, "no active turn to interrupt"))
    events = []
    sink = NativeOutput(AsyncMock(), Mock(), Mock(), {}, {}, AsyncMock(), set(), input_event=events.append)
    ctx = SimpleNamespace(cid="c", sid="s", turn_id="logical")
    final = api.Turn(id="physical", status="completed", items_view="full", items=[{
        "type": "userMessage", "id": "item", "clientId": "m", "content": [{"type": "text", "text": "more"}],
    }])

    async def interrupt(_turn_id):
        assert await sessions.steer("c", "s", "logical", SteerTurnInput("m", "more"))
        raise asyncio.CancelledError

    client.next_turn_notification = AsyncMock(side_effect=interrupt)
    with patch("agent.adapters.protocol.native.recorded_turn", return_value=final) as history:
        with pytest.raises(asyncio.CancelledError):
            await kernel._stream_turn(client, "thread", "physical", SimpleNamespace(context=ctx), sink)
        history.assert_awaited_once_with(client, client.receipts, "thread", "logical")
    assert [event.type for event in events] == ["turn.started", "turn.input.accepted"]
    sink.transcript.append.assert_called_once()
    assert sink.submission_result.ok and sink.active_input is None


@pytest.mark.anyio
@pytest.mark.parametrize("case", ["echo", "lost", "discarded", "ambiguous", "unreadable", "unknown"])
async def test_steer_only_commits_after_echo_or_verified_history(tmp_path, case):
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    sessions = NativeSessions(NativeRuntime(tmp_path / "runtime", tmp_path), Mock(), str, Mock(), str)
    runtime = TuiRuntime()
    client = Mock()
    ctx = SimpleNamespace(cid="c", sid="s", turn_id="logical")
    control = TuiTurnInputControl(
        _Controller(), runtime, _SessionState(), cid="c", sid="s", turn_id="logical", protocol_client=sessions,
    )
    sink = NativeOutput(
        AsyncMock(), Mock(), Mock(), {}, {}, AsyncMock(), set(), input_event=control.handle_event,
        source_thread=("thread", client),
    )
    original = api.ThreadItem.model_validate({
        "type": "userMessage", "id": "one", "clientId": "logical", "content": [{"type": "text", "text": "first"}],
    })
    echo = api.ThreadItem.model_validate({
        "type": "userMessage", "id": "two", "clientId": "additional", "content": [{"type": "text", "text": "more"}],
    })

    async def request(method, params, *, response_model):
        if method == "turn/steer":
            if case in {"lost", "unknown"}:
                raise TimeoutError("missing admission response")
            return api.TurnSteerResponse(turn_id="physical")
        assert method == "thread/items/list"
        assert params["threadId"] == "thread" and params["turnId"] == "physical"
        if case == "unreadable":
            raise OSError("unavailable")
        items = [original]
        if case == "lost":
            items.append(echo)
        if case == "ambiguous":
            items.extend([echo, echo])
        return response_model(data=[{"turnId": "physical", "item": item} for item in items])

    client.request = AsyncMock(side_effect=request)
    try:
        with bind_turn_input(
            sessions, client, "thread", "physical", SimpleNamespace(context=ctx), sink.transcript, control.handle_event,
        ) as sink.active_input:
            assert control.submit(TuiSubmission("more", "more", {}, client_message_id="additional"), False)
            await asyncio.sleep(0)
            assert runtime.submissions.pending_steers.active
            sink.transcript.append.assert_not_called()
            event = api.ItemStartedNotification(thread_id="thread", turn_id="physical", item=echo, started_at_ms=1)
            await sink.consume(event.model_copy(update={"thread_id": "other"}), "physical")
            await sink.consume(event.model_copy(update={"turn_id": "other"}), "physical")
            assert runtime.submissions.pending_steers.active
            if case == "echo":
                await sink.consume(event, "physical")
                await sink.consume(event, "physical")
                assert not runtime.submissions.pending_steers.active
            turn = api.Turn(id="physical", status="interrupted", items=[], items_view="notLoaded")
            await sink.finish(turn)
        await control.close()
        confirmed = case in {"echo", "lost"}
        assert sink.transcript.append.call_count == int(confirmed)
        assert runtime.submissions.rejected_steers.active == (case == "discarded")
        assert runtime.uncertain_steers_active == (case in {"ambiguous", "unreadable", "unknown"})
        assert client.request.await_count == (1 if case == "echo" else 2)
        if confirmed:
            assert runtime.document.blocks[-1].prompt == "more"
        elif case == "discarded":
            assert runtime.restore_interrupted_submissions()
            assert runtime.screen.input.buffer.text == "more"
    finally:
        await control.close()
        await runtime.close()


@pytest.mark.anyio
@pytest.mark.parametrize(("case", "expected"), [
    ("no_turn", False), ("busy", False), ("lost", None), ("internal", None), ("foreign", None),
])
async def test_steer_checks_explicit_rejection_and_response_identity(tmp_path, case, expected):
    errors = pytest.importorskip("agent_runtime.errors")
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    runtime = NativeRuntime(tmp_path / "runtime", tmp_path)
    sessions = NativeSessions(runtime, Mock(), str, Mock(), str)
    kernel = NativeKernel(runtime, sessions.history, sessions=sessions)
    client = Mock()
    client.request = AsyncMock(
        side_effect={
            "no_turn": errors.InvalidRequestError(-32600, "no active turn to steer"),
            "busy": errors.JsonRpcError(-32001, "overloaded"),
            "lost": errors.TransportClosedError("lost"),
            "internal": errors.InternalRpcError(-32603, "unknown"),
        }.get(case),
        return_value=api.TurnSteerResponse(turn_id="other"),
    )
    context = SimpleNamespace(cid="c", sid="s", turn_id="host")
    sink = Mock()
    events = []
    sink.input_event = events.append

    async def stream(_client, _turn):
        value = SteerTurnInput("m", "additional message")
        for _ in range(2):
            assert await sessions.steer("c", "s", "host", value) is expected
        return RunResult(status="completed")

    sink.stream = stream
    await kernel._stream_turn(client, "tid", "physical", SimpleNamespace(context=context), sink)
    client.request.assert_awaited_once()
    assert [event.type for event in events] == ["turn.started"]
    sink.transcript.append.assert_not_called()


@pytest.mark.anyio
async def test_rejection_during_stream_does_not_undo_an_accepted_turn(tmp_path):
    sdk = pytest.importorskip("agent_runtime")
    errors = pytest.importorskip("agent_runtime.errors")
    kernel = NativeKernel(NativeRuntime(tmp_path / "runtime", tmp_path), Mock())
    context = SimpleNamespace(turn_id="key", cid="c", sid="s", session_state=Mock())
    execution = SimpleNamespace(context=context, goal=None, message="hello", input_payload={})
    client = Mock()
    client.submit_once = AsyncMock(return_value=sdk.TurnSubmission("physical", True))
    sink = Mock()
    sink.stream = AsyncMock(side_effect=errors.InvalidParamsError(-32602, "later request failed"))
    with sdk.ReceiptStore() as store:
        token = ("turn", "tid", "key")
        store.claim(token, {})
        store.record(token, "accepted", "physical", {})
        client.receipts = store
        result = await kernel._submit(client, "tid", execution, sink)
        assert result.status == "reconciliation_required"
        context.session_state.observe_kernel_turn.assert_called_once_with("c", "s", "key", terminal=False)


@pytest.mark.anyio
@pytest.mark.parametrize("case", ["unique", "missing", "duplicate", "changed", "legacy", "active"])
async def test_unknown_start_requires_unique_input_across_all_pages(case):
    sdk = pytest.importorskip("agent_runtime")
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    client = AsyncMock()

    def page(turn, message_id, cursor=None):
        return api.ThreadItemsListResponse.model_validate({
            "data": [{"turnId": turn, "item": {
                "id": f"item-{turn}", "type": "userMessage", "clientId": message_id, "content": [],
            }}],
            "nextCursor": cursor,
        })

    client.request.side_effect = [
        page("physical", "logical" if case != "missing" else None, "next"),
        page("other" if case == "duplicate" else "physical", "logical" if case == "duplicate" else "steer"),
        api.ThreadTurnsListResponse.model_validate({"data": [
            {"id": "compact", "status": "completed", "items": []},
            {"id": "physical", "status": "inProgress" if case == "active" else "completed", "items": []},
        ]}),
        page("physical", "different" if case == "changed" else "logical"),
    ]
    with sdk.ReceiptStore() as store:
        store.claim(("turn", "tid", "logical"), {})
        original = store.turn("tid", "logical")
        result = await recorded_turn(
            client, store, "tid", "logical", client_message_id=None if case == "legacy" else "logical",
        )
        assert (result.id if result else None) == ("physical" if case == "unique" else None)
        assert store.turn("tid", "logical") == original
    if case == "legacy":
        client.request.assert_not_called()
    else:
        first, second = client.request.await_args_list[:2]
        assert "turnId" not in first.args[1]
        assert second.args[1]["cursor"] == "next"
    client.submit_once.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize(("stored", "current", "latest", "expected"), [
    ("active", "active", "physical", None),
    ("active", "paused", "other", None),
    ("active", "paused", "physical", "interrupted"),
    ("active", "complete", "physical", "completed"),
    ("budgetLimited", None, "other", "interrupted"),
    ("accepted", None, "other", "completed"),
])
async def test_receipt_checks_last_goal_turn_and_pages_only_the_matched_items(stored, current, latest, expected):
    sdk = pytest.importorskip("agent_runtime")
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    client = AsyncMock()
    pages = []
    if current:
        pages.append(SimpleNamespace(goal=SimpleNamespace(thread_id="tid", status=api.ThreadGoalStatus(current))))
    for identity in ([latest, "physical"] if latest != "physical" else [latest]):
        turn = api.Turn.model_validate({"id": identity, "status": "completed", "items": []})
        pages.append(SimpleNamespace(data=[turn], next_cursor="next" if identity != "physical" else None))
    pages.append(SimpleNamespace(data=[], next_cursor=None))
    client.request.side_effect = pages
    with sdk.ReceiptStore() as store:
        key = ("turn", "tid", "logical")
        store.claim(key, {})
        store.record(key, stored, "physical", {})
        result = await recorded_turn(client, store, "tid", "logical")
    assert (result.status.value if result else None) == expected
    item_requests = [call.args[1]["turnId"] for call in client.request.await_args_list if call.args[0] == "thread/items/list"]
    assert item_requests == (["physical"] if expected else [])


@pytest.mark.anyio
async def test_matching_turn_on_a_looping_history_page_is_not_confirmed():
    sdk = pytest.importorskip("agent_runtime")
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    client = AsyncMock()
    client.request.side_effect = [
        api.ThreadTurnsListResponse.model_validate({
            "data": [{"id": turn, "status": "completed", "items": []}], "nextCursor": "loop",
        })
        for turn in ("other", "physical")
    ]
    with sdk.ReceiptStore() as store:
        key = ("turn", "tid", "logical")
        store.claim(key, {})
        store.record(key, "accepted", "physical", {})
        with pytest.raises(ValueError, match="重复历史游标"):
            await recorded_turn(client, store, "tid", "logical")
    assert client.request.await_count == 2


@pytest.mark.anyio
async def test_foreign_goal_cannot_unlock_a_pending_turn():
    sdk = pytest.importorskip("agent_runtime")
    client = AsyncMock()
    client.request.return_value = SimpleNamespace(goal=SimpleNamespace(thread_id="other"))
    with sdk.ReceiptStore() as store:
        key = ("turn", "tid", "logical")
        store.claim(key, {})
        store.record(key, "active", "physical", {})
        assert await recorded_turn(client, store, "tid", "logical") is None
    client.request.assert_awaited_once()
    assert client.request.await_args.args == ("thread/goal/get", {"threadId": "tid"})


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
            page = SimpleNamespace(data=[turn.model_copy(update={"id": "different"})], next_cursor=None)
            items = SimpleNamespace(
                data=[SimpleNamespace(turn_id=turn.id, item=item) for item in turn.items],
                next_cursor=None,
            )
            client.request.return_value = page
            mismatch = await application.reconcile_local_session(command.session_id, sessions)
            assert mismatch.pending and not mismatch.confirmed_turns
            page.data = [turn.model_copy(update={"items": []})]
            client.request.side_effect = [page, items, page, items]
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
            assert [call.args[0] for call in client.request.await_args_list] == [
                "thread/turns/list", "thread/turns/list", "thread/items/list", "thread/turns/list", "thread/items/list",
            ]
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
