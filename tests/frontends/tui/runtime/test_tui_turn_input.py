# -*- coding: utf-8 -*-

"""验证 TUI 输入到 Turn 启动、取消和恢复的状态转换。

这些场景共享同一输入状态机，维持整体可保留并发转换的顺序约束。
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from agent.ports import (
    ProtocolCommandClient,
    ProtocolCommandError,
)
from frontends.interaction.contracts import PromptContext
from frontends.tui.adapters.application import TuiApplicationSink
from frontends.tui.core.queued import TuiSubmission
from frontends.tui.core.render import fragments_text
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.core.interrupt import InterruptDisposition
from frontends.tui.core.styles import (
    TERMINAL_CYAN_STYLE,
    prompt_style,
    query_block,
    text_block,
)
from frontends.tui.session import turn_input as turn_input_session
from frontends.tui.session.turn import execute_tui_model_turn
from frontends.tui.session.turn_input import (
    TuiTurnInputControl,
    TurnInputPhase,
)
from protocol.schema.stream_events import (
    MarkerEvent,
    SessionTitleUpdatedEvent,
    TurnCompletedEvent,
    TurnInputAcceptedEvent,
)
from protocol.schema.turn_inputs import TurnInput
from tests.fixtures import public_identifiers as published


@pytest.fixture
def protocol_client() -> ProtocolCommandClient:
    """返回只记录 TUI 轮次控制命令的协议端口。"""
    async def reconcile(**kwargs):
        client_message_ids = tuple(kwargs["client_message_ids"])
        return SimpleNamespace(
            committed_ids=client_message_ids,
            pending_ids=(),
            retry_ids=(),
            unknown_ids=(),
        )

    client = Mock(spec=ProtocolCommandClient)
    client.steer_turn = AsyncMock(
        return_value=SimpleNamespace(status="accepted")
    )
    client.interrupt_turn = AsyncMock(
        return_value=SimpleNamespace(status="accepted")
    )
    client.get_turn_status = AsyncMock(return_value=SimpleNamespace(
        status="interrupted",
        terminal=None,
    ))
    client.reconcile_turn_inputs = AsyncMock(side_effect=reconcile)
    return client


class _Attachments(object):
    def __init__(self, items=()) -> None:
        self.items = list(items)

    def has_pending_attachments(self) -> bool:
        return bool(self.items)

    def consume_pending_attachments(self):
        items = list(self.items)
        self.items.clear()
        return items

    def replace_pending_attachments(self, items) -> None:
        self.items = list(items)

    def pending_attachments_snapshot(self):
        return tuple(self.items)


class _State(object):
    def __init__(self, extras=None) -> None:
        self.extras = dict(extras or {})

    def consume_pending_prompt_extras(self):
        extras = dict(self.extras)
        self.extras.clear()
        return extras

    def replace_pending_prompt_extras(self, extras) -> None:
        self.extras = dict(extras)


def _submission(text: str) -> TuiSubmission:
    return TuiSubmission(
        value=text,
        editable_text=text,
        paste_store={},
        client_message_id=f"message_{text.replace(' ', '_')}",
    )


def _mark_started(
    control: TuiTurnInputControl,
    turn_id: str = "turn_001",
) -> None:
    control.handle_event(MarkerEvent(type="turn.started", turn_id=turn_id))


@pytest.mark.anyio
@pytest.mark.parametrize("phase", ["preparing", "submitted", "settled"])
async def test_interrupt_cancels_local_execution_only_outside_remote_turn(
    protocol_client: ProtocolCommandClient,
    phase: str,
) -> None:
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()), runtime, _State(),
        cid="cid_1", sid="sid_1", turn_id="turn_001",
        protocol_client=protocol_client,
    )
    cancel = Mock()
    control.bind_local_execution(cancel)
    try:
        if phase != "preparing":
            control.begin_remote_submission()
        if phase == "settled":
            _mark_started(control)
            control.handle_event(_completed())
        assert control.request_interrupt()
        assert control.request_interrupt()
        await asyncio.sleep(0)
        assert cancel.call_count == (0 if phase == "submitted" else 1)
        assert protocol_client.interrupt_turn.await_count == (1 if phase == "submitted" else 0)
    finally:
        await control.close()
        await runtime.close()


def _completed(
    *,
    turn_id: str = "turn_001",
    status: str = "completed",
    event_seq: int = 1,
) -> TurnCompletedEvent:
    """构造单一权威终态事件。"""
    return TurnCompletedEvent(
        type="turn.completed",
        turn_id=turn_id,
        event_seq=event_seq,
        status=status,
        last_event_seq=event_seq,
        completed_at=1.0,
    )


def test_session_title_event_updates_cursor_and_emits_resume_coordinates(
    protocol_client: ProtocolCommandClient,
) -> None:
    runtime = TuiRuntime()
    application = SimpleNamespace(emit=Mock())
    conversation = SimpleNamespace(update_title=Mock(return_value=True))
    controller = SimpleNamespace(
        attach=_Attachments(),
        conversation=conversation,
        frontend=SimpleNamespace(application=application),
    )
    control = TuiTurnInputControl(
        controller,
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    event = SessionTitleUpdatedEvent(
        type="session.title.updated",
        proto="runtime.v1",
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        event_seq=2,
        title="Review current changes",
    )

    assert control.handle_event(event) is None

    conversation.update_title.assert_called_once_with(
        "cid_1",
        "sid_1",
        "Review current changes",
        source="stream",
    )
    view = application.emit.call_args.args[0]
    assert view.type == "session.title.updated"
    assert fragments_text(view.renderable.fragments) == (
        "• Session renamed to Review current changes. To resume this session "
        f"run {published.RESUME}, then select Review current changes (sid_1)"
    )
    cyan_style = prompt_style(TERMINAL_CYAN_STYLE)
    highlighted = [
        text
        for style, text in view.renderable.fragments
        if style == cyan_style
    ]
    assert highlighted == [
        "Review current changes",
        published.RESUME,
        "Review current changes (sid_1)",
    ]
    assert all("dim" not in style for style, _text in view.renderable.fragments)

    stale = SessionTitleUpdatedEvent(
        type="session.title.updated",
        proto="runtime.v1",
        cid="cid_stale",
        sid="sid_stale",
        turn_id="turn_001",
        event_seq=3,
        title="Stale title",
    )
    control.handle_event(stale)
    conversation.update_title.assert_called_once()
    application.emit.assert_called_once()


@pytest.mark.anyio
async def test_review_turn_defers_plain_input_without_sending_steer(
    protocol_client: ProtocolCommandClient,
) -> None:
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
        allow_steer=False,
    )
    _mark_started(control)
    submission = _submission("next turn")

    assert control.submit(submission, False)
    await asyncio.sleep(0)

    protocol_client.steer_turn.assert_not_awaited()
    queued = runtime.submissions.queued_messages.pop_next()
    assert queued is not None
    assert queued.value == submission.value
    assert queued.client_message_id == submission.client_message_id
    assert queued.payload_bound
    await control.close()


@pytest.mark.anyio
async def test_interrupt_phase_stops_queued_steers_before_terminal(
    protocol_client: ProtocolCommandClient,
) -> None:
    first_steer_started = asyncio.Event()

    async def wait_for_cancel(**_kwargs):
        first_steer_started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    protocol_client.steer_turn = AsyncMock(side_effect=wait_for_cancel)
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )

    assert control.phase is TurnInputPhase.WAITING_START
    _mark_started(control)
    assert control.phase is TurnInputPhase.ACTIVE
    assert control.submit(_submission("first"), False)
    assert control.submit(_submission("second"), False)
    await first_steer_started.wait()

    assert control.request_interrupt()
    assert control.phase is TurnInputPhase.INTERRUPTING
    await asyncio.sleep(0)
    assert protocol_client.steer_turn.await_count == 1

    control.handle_event(_completed(status="interrupted", event_seq=2))
    assert control.phase is TurnInputPhase.INTERRUPTED_SETTLED
    await control.close()

    assert control.phase is TurnInputPhase.CLOSED
    assert protocol_client.steer_turn.await_count == 1
    await runtime.close()


@pytest.mark.anyio
async def test_steer_requests_wait_for_matching_turn_start(
    protocol_client: ProtocolCommandClient,
) -> None:
    steer = AsyncMock(return_value=SimpleNamespace(status="accepted"))
    interrupt = AsyncMock(return_value=SimpleNamespace(status="accepted"))
    protocol_client.steer_turn = steer
    protocol_client.interrupt_turn = interrupt
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    assert control.submit(_submission("too early"), False)
    assert runtime.submissions.pending_steers.active
    assert not runtime.submissions.queued_messages.active
    assert not runtime.submissions.rollback_queued_input()
    steer.assert_not_awaited()

    assert control.submit(_submission("queue early"), True)
    assert runtime.submissions.rollback_queued_input()
    interrupt.assert_not_awaited()

    _mark_started(control, "turn_other")
    await asyncio.sleep(0)
    steer.assert_not_awaited()

    _mark_started(control)
    assert control.submit(_submission("ready"), False)
    while steer.await_count < 2:
        await asyncio.sleep(0)
    await control.close()

    assert [
        call.kwargs["turn_input"].text
        for call in steer.await_args_list
    ] == ["too early", "ready"]
    interrupt.assert_not_awaited()


@pytest.mark.anyio
async def test_continuation_activation_preserves_local_steer_fifo(
    protocol_client: ProtocolCommandClient,
) -> None:
    steer = AsyncMock(return_value=SimpleNamespace(status="accepted"))
    protocol_client.steer_turn = steer
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )

    assert control.submit(_submission("first local"), False)
    assert control.submit(_submission("second local"), False)
    control.activate(SimpleNamespace(
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_002",
    ))
    _mark_started(control, "turn_002")
    while steer.await_count < 2:
        await asyncio.sleep(0)
    await control.close()

    assert [
        call.kwargs["turn_input"].client_message_id
        for call in steer.await_args_list
    ] == ["message_first_local", "message_second_local"]


@pytest.mark.anyio
async def test_unsettled_continuation_retains_sent_steer_as_uncertain(
    protocol_client: ProtocolCommandClient,
) -> None:
    steer = AsyncMock(return_value=SimpleNamespace(status="accepted"))
    protocol_client.steer_turn = steer
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    submission = _submission("old turn")

    assert control.submit(submission, False)
    while steer.await_count < 1:
        await asyncio.sleep(0)
    control.activate(SimpleNamespace(
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_002",
    ))

    assert runtime.uncertain_steers_active
    assert runtime.submissions.rollback_queued_input()
    assert runtime.screen.input.buffer.text == submission.editable_text
    await control.close()


@pytest.mark.anyio
async def test_settled_continuation_retries_unaccepted_steer_with_same_identity(
    protocol_client: ProtocolCommandClient,
) -> None:
    steer = AsyncMock(return_value=SimpleNamespace(status="accepted"))
    protocol_client.steer_turn = steer
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    submission = _submission("retry in continuation")

    assert control.submit(submission, False)
    while steer.await_count < 1:
        await asyncio.sleep(0)
    control.handle_event(_completed())
    control.activate(SimpleNamespace(
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_002",
    ))
    _mark_started(control, "turn_002")

    async with asyncio.timeout(1.0):
        while steer.await_count < 2:
            await asyncio.sleep(0)

    assert [
        call.kwargs["turn_id"]
        for call in steer.await_args_list
    ] == ["turn_001", "turn_002"]
    assert [
        call.kwargs["turn_input"].client_message_id
        for call in steer.await_args_list
    ] == [submission.client_message_id, submission.client_message_id]

    accepted = control.handle_event(TurnInputAcceptedEvent(
        type="turn.input.accepted",
        turn_id="turn_002",
        client_message_id=submission.client_message_id,
    ))
    assert accepted is not None
    await control.close()
    assert not runtime.submissions.pending_steers.active
    assert not runtime.submissions.rejected_steers.active


@pytest.mark.anyio
async def test_continuation_retires_hanging_previous_turn_steer_worker(
    protocol_client: ProtocolCommandClient,
) -> None:
    first_started = asyncio.Event()
    first_cancelled = asyncio.Event()

    async def steer_request(**kwargs):
        if kwargs["turn_id"] == "turn_001":
            first_started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                first_cancelled.set()
                raise
        return SimpleNamespace(status="accepted")

    steer = AsyncMock(side_effect=steer_request)
    protocol_client.steer_turn = steer
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    submission = _submission("retry after hanging request")

    assert control.submit(submission, False)
    await first_started.wait()
    control.handle_event(_completed())
    control.activate(SimpleNamespace(
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_002",
    ))
    _mark_started(control, "turn_002")

    async with asyncio.timeout(1.0):
        await first_cancelled.wait()
        while steer.await_count < 2:
            await asyncio.sleep(0)

    assert [
        call.kwargs["turn_id"]
        for call in steer.await_args_list
    ] == ["turn_001", "turn_002"]
    assert [
        call.kwargs["turn_input"].client_message_id
        for call in steer.await_args_list
    ] == [submission.client_message_id, submission.client_message_id]
    await control.close()


@pytest.mark.anyio
async def test_uncommitted_input_retries_before_tab_queue_after_completion(
    protocol_client: ProtocolCommandClient,
) -> None:
    steer = AsyncMock(return_value=SimpleNamespace(status="accepted"))
    protocol_client.steer_turn = steer

    runtime = TuiRuntime()
    attachments = _Attachments([{"kind": "image", "name": "screen.png"}])
    state = _State({"source": "selection"})
    control = TuiTurnInputControl(
        SimpleNamespace(attach=attachments),
        runtime,
        state,
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)

    assert control.submit(_submission("steer now"), False)
    assert control.submit(_submission("tab follow up"), True)
    await asyncio.sleep(0)

    assert runtime.submissions.pending_steers.active
    assert runtime.submissions.queued_messages.active

    sent = steer.await_args.kwargs["turn_input"]
    assert sent.client_message_id == "message_steer_now"
    assert sent.attachments == ({"kind": "image", "name": "screen.png"},)
    assert sent.extras == {"source": "selection"}

    control.handle_event(_completed())
    await control.close()

    assert not runtime.submissions.pending_steers.active
    assert runtime.submissions.rejected_steers.active
    assert "steer now" in "".join(
        text for _style, text in runtime.screen._queued_fragments(width=80)
    )
    first = await runtime.submissions.read_submission()
    assert first.value == "steer now"
    assert first.attachments == sent.attachments
    assert first.extras == sent.extras
    queued = await runtime.submissions.read_submission()
    assert queued.client_message_id == "message_tab_follow_up"
    assert queued.value == "tab follow up"
    assert queued.attachments == ()
    assert queued.extras == {}


@pytest.mark.anyio
async def test_completed_enter_can_be_restored_after_server_rejection(
    protocol_client: ProtocolCommandClient,
) -> None:
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    submission = _submission("continue next")

    assert control.submit(submission, False)
    await asyncio.sleep(0)
    control.handle_event(_completed())
    await control.close()

    assert not runtime.submissions.pending_steers.active
    assert not runtime.submissions.queued_messages.active
    assert runtime.submissions.rejected_steers.active
    queue_text = "".join(
        text for _style, text in runtime.screen._queued_fragments(width=80)
    )
    assert "Messages to be submitted at end of turn" in queue_text
    assert submission.visible_text in queue_text
    assert runtime.submissions.rollback_queued_input()
    assert runtime.screen.input.buffer.text == submission.editable_text
    assert not runtime.submissions.rejected_steers.active

@pytest.mark.anyio
async def test_completion_keeps_local_tab_queue_fifo(
    protocol_client: ProtocolCommandClient,
) -> None:
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )

    assert control.submit(_submission("first local"), True)
    assert control.submit(_submission("second local"), True)
    assert control.handle_event(_completed()) is None

    first = await runtime.submissions.read_submission()
    second = await runtime.submissions.read_submission()
    assert first.value == "first local"
    assert second.value == "second local"


def test_tab_queue_captures_payload_and_restores_editable_draft(
    protocol_client: ProtocolCommandClient,
) -> None:
    runtime = TuiRuntime()
    attachments = _Attachments([{"kind": "image", "name": "screen.png"}])
    state = _State({"source": "selection"})
    control = TuiTurnInputControl(
        SimpleNamespace(attach=attachments),
        runtime,
        state,
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    runtime.bind_queued_restore_handler(control.restore_draft)

    assert control.submit(_submission("edit locally"), True)
    assert not attachments.has_pending_attachments()
    assert state.consume_pending_prompt_extras() == {}
    assert runtime.submissions.rollback_queued_input()

    assert runtime.screen.input.buffer.text == "edit locally"
    assert attachments.consume_pending_attachments() == [
        {"kind": "image", "name": "screen.png"}
    ]
    assert state.consume_pending_prompt_extras() == {"source": "selection"}


@pytest.mark.anyio
async def test_model_turn_binds_queued_draft_restore_for_its_lifetime() -> None:
    runtime = TuiRuntime()
    started = asyncio.Event()
    finished = asyncio.Event()

    async def turn() -> None:
        started.set()
        await finished.wait()

    control = SimpleNamespace(
        submit=Mock(return_value=True),
        restore_draft=Mock(),
        interrupt=Mock(),
        close=AsyncMock(),
    )
    task = asyncio.create_task(execute_tui_model_turn(
        SimpleNamespace(emit=Mock()),
        runtime,
        turn(),
        turn_input_control=control,
    ))
    await started.wait()

    runtime.defer_submission(_submission("during turn"))
    assert runtime.submissions.rollback_queued_input()
    control.restore_draft.assert_called_once()

    finished.set()
    await task

    runtime.defer_submission(_submission("after turn"))
    assert runtime.submissions.rollback_queued_input()
    control.restore_draft.assert_called_once()
    control.close.assert_awaited_once()


@pytest.mark.anyio
async def test_model_turn_keeps_restore_handler_for_uncertain_payload() -> None:
    runtime = TuiRuntime()
    submission = TuiSubmission(
        value="uncertain",
        editable_text="uncertain",
        paste_store={},
        client_message_id="message_uncertain",
        attachments=({"kind": "image"},),
        extras={"source": "selection"},
        payload_bound=True,
    )

    async def close() -> None:
        runtime.retain_uncertain_steer(submission)

    control = SimpleNamespace(
        submit=Mock(return_value=True),
        restore_draft=Mock(),
        interrupt=Mock(),
        close=close,
    )

    await execute_tui_model_turn(
        SimpleNamespace(emit=Mock()),
        runtime,
        asyncio.sleep(0),
        turn_input_control=control,
    )

    assert runtime.submissions.rollback_queued_input()
    control.restore_draft.assert_called_once_with(submission)


@pytest.mark.anyio
async def test_application_failure_with_input_control_preserves_original_error(
) -> None:
    runtime = TuiRuntime()
    error = RuntimeError("application output failed")
    runtime.wait_for_application_failure = AsyncMock(return_value=error)
    cancelled = asyncio.Event()

    async def turn() -> None:
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    control = SimpleNamespace(
        submit=Mock(return_value=True),
        restore_draft=Mock(),
        close=AsyncMock(),
    )

    with pytest.raises(RuntimeError, match="application output failed"):
        await execute_tui_model_turn(
            SimpleNamespace(emit=Mock()),
            runtime,
            turn(),
            turn_input_control=control,
        )

    assert cancelled.is_set()
    control.close.assert_awaited_once()
    assert not runtime.execution_active


@pytest.mark.anyio
async def test_not_steerable_input_falls_back_to_local_next_turn(
    protocol_client: ProtocolCommandClient,
) -> None:
    protocol_client.steer_turn = AsyncMock(
        return_value=SimpleNamespace(status="turn_not_steerable")
    )
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    submission = _submission("retry next")

    assert control.submit(submission, False)
    await control.close()

    assert not runtime.submissions.pending_steers.active
    assert not runtime.submissions.queued_messages.active
    assert runtime.submissions.rejected_steers.active
    assert submission.visible_text in "".join(
        text for _style, text in runtime.screen._queued_fragments(width=80)
    )
    assert runtime.submissions.can_rollback_queued_input

    queued = await runtime.submissions.read_submission()
    assert queued.client_message_id == submission.client_message_id


@pytest.mark.anyio
async def test_sampling_acceptance_removes_immediate_input_from_next_turn(
    protocol_client: ProtocolCommandClient,
) -> None:
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    submission = _submission("accepted steer")

    assert control.submit(submission, False)
    await asyncio.sleep(0)
    assert runtime.submissions.pending_steers.active
    accepted = control.handle_event(TurnInputAcceptedEvent(
        type="turn.input.accepted",
        turn_id="turn_001",
        client_message_id=submission.client_message_id,
    ))

    assert accepted == TurnInput(
        client_message_id=submission.client_message_id,
        text="accepted steer",
    )
    assert not runtime.submissions.pending_steers.active
    await control.close()
    assert not runtime.submissions.queued_messages.active
    assert runtime.document.blocks[-1].kind == "user"
    assert runtime.document.blocks[-1].turn_id == "turn_001"
    assert runtime.document.blocks[-1].prompt == "accepted steer"


@pytest.mark.anyio
async def test_sampling_acceptance_binds_input_behind_active_tool(
    protocol_client: ProtocolCommandClient,
) -> None:
    runtime = TuiRuntime()
    runtime.append_block(query_block("original request"), kind="user")
    assert runtime.bind_submitted_turn("turn_001", "original request")
    runtime.set_active_renderable(
        text_block("Running long shell command"),
        kind="operation",
    )
    attachments = _Attachments([{"kind": "image", "name": "screen.png"}])
    state = _State({"source": "selection"})
    control = TuiTurnInputControl(
        SimpleNamespace(attach=attachments),
        runtime,
        state,
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    submission = _submission("accepted during tool")

    assert control.submit(submission, False)
    await asyncio.sleep(0)

    accepted = control.handle_event(TurnInputAcceptedEvent(
        type="turn.input.accepted",
        turn_id="turn_001",
        client_message_id=submission.client_message_id,
    ))

    assert accepted == TurnInput(
        client_message_id=submission.client_message_id,
        text=submission.value,
        attachments=({"kind": "image", "name": "screen.png"},),
        extras={"source": "selection"},
    )
    assert not runtime.submissions.pending_steers.active
    live_tail = runtime.document.transcript_snapshot().live_tail
    assert live_tail is not None
    accepted_cell = live_tail.cells[-1]
    assert accepted_cell.kind == "user"
    assert accepted_cell.turn_id == "turn_001"
    assert accepted_cell.prompt == submission.value
    assert accepted_cell.attachments == accepted.attachments
    assert accepted_cell.extras == accepted.extras
    assert submission.value in fragments_text(
        runtime.screen.transcript_fragments()
    )

    runtime.commit_active_renderable(text_block("Completed long shell command"))
    assert runtime.document.blocks[-1] == accepted_cell
    await control.close()


@pytest.mark.anyio
async def test_response_loss_stays_pending_until_late_acceptance(
    protocol_client: ProtocolCommandClient,
) -> None:
    steer = AsyncMock(side_effect=[
        ProtocolCommandError("response_lost", "response lost", retryable=True),
        ProtocolCommandError("response_lost", "response lost", retryable=True),
    ])
    protocol_client.steer_turn = steer
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    submission = _submission("accepted despite response loss")

    assert control.submit(submission, False)
    while steer.await_count < 2:
        await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert runtime.submissions.pending_steers.active
    assert not runtime.submissions.can_rollback_queued_input

    accepted = control.handle_event(TurnInputAcceptedEvent(
        type="turn.input.accepted",
        turn_id="turn_001",
        client_message_id=submission.client_message_id,
    ))

    assert accepted == TurnInput(
        client_message_id=submission.client_message_id,
        text=submission.value,
    )
    assert runtime.discard_rejected_steer(submission.client_message_id) is None
    assert runtime.document.blocks[-1].prompt == submission.value
    await control.close()


@pytest.mark.anyio
async def test_closing_turn_clears_unsettled_steer_display(
    protocol_client: ProtocolCommandClient,
) -> None:
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)

    assert control.submit(_submission("unsettled"), False)
    assert runtime.submissions.pending_steers.active

    await control.close()

    assert not runtime.submissions.pending_steers.active


@pytest.mark.anyio
async def test_completion_retries_unfinished_steer_without_losing_input(
    protocol_client: ProtocolCommandClient,
) -> None:
    request_started = asyncio.Event()

    async def steer(**_kwargs):
        request_started.set()
        await asyncio.Future()

    protocol_client.steer_turn = AsyncMock(side_effect=steer)
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    submission = _submission("in flight")

    assert control.submit(submission, False)
    await request_started.wait()
    control.handle_event(_completed())

    await asyncio.wait_for(control.close(), timeout=1.0)

    assert not runtime.submissions.pending_steers.active
    assert not runtime.submissions.queued_messages.active
    assert runtime.submissions.can_rollback_queued_input
    restored = await runtime.submissions.read_submission()
    assert restored.client_message_id == submission.client_message_id


@pytest.mark.anyio
async def test_unconfirmed_sent_steer_is_retried_with_original_payload(
    protocol_client: ProtocolCommandClient,
) -> None:
    async def retry(**kwargs):
        return SimpleNamespace(
            committed_ids=(),
            pending_ids=(),
            retry_ids=tuple(kwargs["client_message_ids"]),
            unknown_ids=(),
        )

    protocol_client.reconcile_turn_inputs = AsyncMock(side_effect=retry)
    runtime = TuiRuntime()
    attachments = _Attachments([{"kind": "image", "name": "screen.png"}])
    state = _State({"source": "selection"})
    control = TuiTurnInputControl(
        SimpleNamespace(attach=attachments),
        runtime,
        state,
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    submission = _submission("retry safely")

    assert control.submit(submission, False)
    await asyncio.sleep(0)
    control.handle_stream_end("fatal")
    await control.close()

    restored = await runtime.submissions.read_submission()
    assert restored.client_message_id == submission.client_message_id
    assert restored.attachments == ({"kind": "image", "name": "screen.png"},)
    assert restored.extras == {"source": "selection"}


@pytest.mark.anyio
async def test_multiple_retry_ids_restore_separately_in_fifo(
    protocol_client: ProtocolCommandClient,
) -> None:
    async def retry(**kwargs):
        return SimpleNamespace(
            committed_ids=(),
            pending_ids=(),
            retry_ids=tuple(kwargs["client_message_ids"]),
            unknown_ids=(),
        )

    protocol_client.reconcile_turn_inputs = AsyncMock(side_effect=retry)
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)

    assert control.submit(_submission("first retry"), False)
    assert control.submit(_submission("second retry"), False)
    while protocol_client.steer_turn.await_count < 2:
        await asyncio.sleep(0)
    await control.close()

    assert runtime.submissions.rejected_steers.active
    queue_text = "".join(
        text for _style, text in runtime.screen._queued_fragments(width=80)
    )
    assert "first retry" in queue_text
    assert "second retry" in queue_text

    first = await runtime.submissions.read_submission()
    second = await runtime.submissions.read_submission()
    assert first.client_message_id == "message_first_retry"
    assert second.client_message_id == "message_second_retry"


@pytest.mark.anyio
async def test_interrupt_reconciles_multiple_pending_steers_in_fifo(
    protocol_client: ProtocolCommandClient,
) -> None:
    async def retry(**kwargs):
        return SimpleNamespace(
            committed_ids=(),
            pending_ids=(),
            retry_ids=tuple(kwargs["client_message_ids"]),
            unknown_ids=(),
        )

    protocol_client.reconcile_turn_inputs = AsyncMock(side_effect=retry)
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)

    assert control.submit(_submission("second query"), False)
    assert control.submit(_submission("third query"), False)
    while protocol_client.steer_turn.await_count < 2:
        await asyncio.sleep(0)

    control.request_interrupt()
    while protocol_client.interrupt_turn.await_count < 1:
        await asyncio.sleep(0)
    await control.close()

    second = await runtime.submissions.read_submission()
    third = await runtime.submissions.read_submission()

    assert second.client_message_id == "message_second_query"
    assert third.client_message_id == "message_third_query"
    protocol_client.interrupt_turn.assert_awaited_once()
    protocol_client.get_turn_status.assert_not_awaited()


@pytest.mark.anyio
async def test_unknown_sent_steer_requires_manual_restore(
    protocol_client: ProtocolCommandClient,
) -> None:
    async def unknown(**kwargs):
        return SimpleNamespace(
            committed_ids=(),
            pending_ids=(),
            retry_ids=(),
            unknown_ids=tuple(kwargs["client_message_ids"]),
        )

    protocol_client.reconcile_turn_inputs = AsyncMock(side_effect=unknown)
    runtime = TuiRuntime()
    attachments = _Attachments([{"kind": "image"}])
    state = _State({"source": "selection"})
    control = TuiTurnInputControl(
        SimpleNamespace(attach=attachments),
        runtime,
        state,
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    runtime.bind_queued_restore_handler(control.restore_draft)
    _mark_started(control)
    submission = _submission("uncertain")

    assert control.submit(submission, False)
    await asyncio.sleep(0)
    await control.close()

    assert runtime.uncertain_steers_active
    assert not runtime.submissions.queued_messages.active
    assert runtime.submissions.rollback_queued_input()
    assert runtime.screen.input.buffer.text == submission.editable_text
    assert attachments.consume_pending_attachments() == [{"kind": "image"}]
    assert state.consume_pending_prompt_extras() == {"source": "selection"}


@pytest.mark.anyio
async def test_pending_reconciliation_retries_until_classified(
    monkeypatch,
    protocol_client: ProtocolCommandClient,
) -> None:
    responses = [
        SimpleNamespace(
            committed_ids=(),
            pending_ids=("message_wait",),
            retry_ids=(),
            unknown_ids=(),
        ),
        SimpleNamespace(
            committed_ids=(),
            pending_ids=(),
            retry_ids=("message_wait",),
            unknown_ids=(),
        ),
    ]
    reconcile = AsyncMock(side_effect=responses)
    protocol_client.reconcile_turn_inputs = reconcile
    monkeypatch.setattr(
        TuiTurnInputControl,
        "RECONCILE_RETRY_INTERVAL_SEC",
        0.001,
    )
    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)

    assert control.submit(_submission("wait"), False)
    await asyncio.sleep(0)
    await control.close()

    assert reconcile.await_count == 2
    restored = await runtime.submissions.read_submission()
    assert restored.client_message_id == "message_wait"


@pytest.mark.anyio
async def test_remote_interrupt_uses_bound_turn_once(
    monkeypatch,
    protocol_client: ProtocolCommandClient,
) -> None:
    interrupt = AsyncMock(return_value=SimpleNamespace(status="accepted"))
    protocol_client.interrupt_turn = interrupt
    monkeypatch.setattr(
        turn_input_session,
        "new_request_id",
        lambda _prefix: "interrupt_request_1",
    )
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        TuiRuntime(),
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)

    control.request_interrupt()
    control.request_interrupt()
    while interrupt.await_count < 1:
        await asyncio.sleep(0)
    await control.close()

    interrupt.assert_awaited_once_with(
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        request_id="interrupt_request_1",
    )


@pytest.mark.anyio
async def test_interrupted_continuation_targets_each_remote_turn_once(
    protocol_client: ProtocolCommandClient,
) -> None:
    interrupt = AsyncMock(return_value=SimpleNamespace(status="accepted"))
    protocol_client.interrupt_turn = interrupt
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        TuiRuntime(),
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)

    assert control.request_interrupt()
    while interrupt.await_count < 1:
        await asyncio.sleep(0)
    control.handle_event(_completed(status="interrupted", event_seq=2))
    control.activate(SimpleNamespace(
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_002",
    ))
    _mark_started(control, "turn_002")
    while interrupt.await_count < 2:
        await asyncio.sleep(0)
    await control.close()

    assert [
        call.kwargs["turn_id"]
        for call in interrupt.await_args_list
    ] == ["turn_001", "turn_002"]


@pytest.mark.anyio
async def test_late_remote_interrupt_accepts_turn_not_steerable(
    protocol_client: ProtocolCommandClient,
) -> None:
    interrupt = AsyncMock(
        return_value=SimpleNamespace(status="turn_not_steerable")
    )
    protocol_client.interrupt_turn = interrupt
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        TuiRuntime(),
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)

    control.request_interrupt()
    while interrupt.await_count < 1:
        await asyncio.sleep(0)
    await control.close()


@pytest.mark.anyio
async def test_remote_interrupt_retries_with_the_same_turn(
    protocol_client: ProtocolCommandClient,
) -> None:
    interrupt = AsyncMock(side_effect=[
        ProtocolCommandError("response_lost", "response lost", retryable=True),
        SimpleNamespace(status="turn_not_steerable"),
    ])
    protocol_client.interrupt_turn = interrupt
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        TuiRuntime(),
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    control.request_interrupt()
    while interrupt.await_count < 2:
        await asyncio.sleep(0)
    await control.close()

    assert interrupt.await_count == 2
    assert interrupt.await_args_list[0] == interrupt.await_args_list[1]


@pytest.mark.anyio
async def test_turn_commands_do_not_retry_deterministic_errors(
    protocol_client: ProtocolCommandClient,
) -> None:
    error = ProtocolCommandError(
        "turn_not_active",
        "turn is no longer active",
        retryable=False,
        details={"status_code": 409},
    )
    protocol_client.steer_turn = AsyncMock(side_effect=error)
    protocol_client.interrupt_turn = AsyncMock(side_effect=error)
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        TuiRuntime(),
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )

    assert not await control._send_steer(
        "cid_1",
        "sid_1",
        "turn_001",
        _submission("deterministic failure"),
    )
    _mark_started(control)
    assert control.request_interrupt()
    while protocol_client.interrupt_turn.await_count < 1:
        await asyncio.sleep(0)

    protocol_client.steer_turn.assert_awaited_once()
    protocol_client.interrupt_turn.assert_awaited_once()
    await control.close()


@pytest.mark.anyio
async def test_remote_interrupt_response_loss_does_not_create_status_owner(
    protocol_client: ProtocolCommandClient,
) -> None:
    interrupt_error = ProtocolCommandError(
        "response_lost",
        "response lost",
        retryable=True,
    )

    protocol_client.interrupt_turn = AsyncMock(side_effect=[
        interrupt_error,
        interrupt_error,
    ])
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        TuiRuntime(),
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)

    control.request_interrupt()
    while protocol_client.interrupt_turn.await_count < 2:
        await asyncio.sleep(0)
    assert protocol_client.interrupt_turn.await_count == 2

    await asyncio.wait_for(control.close(), timeout=0.1)
    protocol_client.get_turn_status.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("first_key", ("ctrl_c", "escape"))
async def test_ctrl_d_stops_observation_after_repeated_interrupts(
    protocol_client: ProtocolCommandClient,
    first_key: str,
) -> None:
    turn_started = asyncio.Event()
    turn_cancelled = asyncio.Event()

    async def turn() -> None:
        turn_started.set()
        try:
            await asyncio.Future()
        finally:
            turn_cancelled.set()

    runtime = TuiRuntime()
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    execution = asyncio.create_task(execute_tui_model_turn(
        SimpleNamespace(emit=Mock()),
        runtime,
        turn(),
        turn_input_control=control,
    ))
    await turn_started.wait()

    runtime.track_pending_steer(TuiSubmission(
        value="pending steer", editable_text="pending steer", paste_store={},
    ))
    runtime.submissions.queued_messages.append(TuiSubmission(
        value="queued follow-up", editable_text="queued follow-up", paste_store={},
    ))
    first_interrupt = (
        runtime.submissions.interrupt_turn
        if first_key == "escape"
        else runtime.submissions.interrupt_input
    )
    assert first_interrupt() is (
        InterruptDisposition.CONSUMED
    )
    while protocol_client.interrupt_turn.await_count < 1:
        await asyncio.sleep(0)
    assert runtime.execution_active
    assert not execution.done()

    if first_key == "escape":
        assert runtime.submission_wait_pending
        assert runtime.submissions.interrupt_input() is InterruptDisposition.CONSUMED
        assert not runtime.submissions.interrupt_state.exit_requested
        assert not runtime.submission_wait_pending
        assert not runtime.submit_pending_steers_after_interrupt
        assert runtime.execution_active
        assert not execution.done()
    for _ in range(3):
        assert runtime.submissions.interrupt_input() is InterruptDisposition.CONSUMED
        assert not runtime.submissions.interrupt_state.exit_requested
        assert not execution.done()
    runtime.submissions.exit_input()
    await asyncio.wait_for(execution, timeout=0.1)

    assert turn_cancelled.is_set()
    protocol_client.interrupt_turn.assert_awaited_once()
    protocol_client.get_turn_status.assert_not_awaited()
    protocol_client.steer_turn.assert_not_awaited()
    assert not runtime.execution_active
    with pytest.raises(EOFError):
        await runtime.submissions.read_submission()

    await runtime.close()


@pytest.mark.anyio
@pytest.mark.parametrize("accepted_count", (0, 1, 2))
@pytest.mark.parametrize("terminal_status", ("interrupted", "completed"))
async def test_escape_displays_before_terminal_and_executes_only_unconsumed_inputs(
    protocol_client: ProtocolCommandClient,
    accepted_count: int,
    terminal_status: str,
) -> None:
    release_terminal = asyncio.Event()
    turn_started = asyncio.Event()

    async def retry_pending(**kwargs):
        return SimpleNamespace(
            committed_ids=(),
            pending_ids=(),
            retry_ids=tuple(kwargs["client_message_ids"]),
            unknown_ids=(),
        )

    async def turn() -> SimpleNamespace:
        turn_started.set()
        await release_terminal.wait()
        control.handle_event(_completed(status=terminal_status, event_seq=3))
        return SimpleNamespace(status=terminal_status)

    protocol_client.reconcile_turn_inputs = AsyncMock(
        side_effect=retry_pending,
    )
    runtime = TuiRuntime()
    sink = TuiApplicationSink(runtime)
    application = SimpleNamespace(emit=Mock(side_effect=sink._emit_active))
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    execution = asyncio.create_task(execute_tui_model_turn(
        application,
        runtime,
        turn(),
        turn_input_control=control,
    ))
    await turn_started.wait()

    buffer = runtime.screen.input.buffer
    for value in ("second query", "third query"):
        buffer.text = value
        buffer.cursor_position = len(value)
        assert runtime.submissions.accept_input(buffer)
    while protocol_client.steer_turn.await_count < 2:
        await asyncio.sleep(0)

    runtime.defer_submission(_submission("tab follow up"))
    buffer.text = "draft remains editable"
    buffer.cursor_position = len(buffer.text)
    pending_ids = runtime.submissions.pending_steers.active_ids

    assert runtime.submissions.interrupt_turn() is (
        InterruptDisposition.CONSUMED
    )
    immediate_preview = fragments_text(
        runtime.screen._queued_fragments(width=100)
    )

    assert "second query" not in immediate_preview
    assert "third query" not in immediate_preview
    assert "tab follow up" in immediate_preview
    assert [block.raw_text for block in runtime.document.blocks] == [
        None,
        "second query\nthird query",
    ]
    assert not runtime.submissions.rejected_steers.active
    assert runtime.submissions.message_queue.empty()
    assert runtime.execution_active
    assert not execution.done()
    application.emit.assert_called_once()
    notice_text = "• Model interrupted to submit steer instructions."
    assert fragments_text(runtime.document.blocks[0].display_block.fragments) == notice_text
    assert runtime.submissions.interrupt_turn() is InterruptDisposition.IGNORED
    application.emit.assert_called_once()
    wait_lease = runtime.activity.lease("wait")
    assert wait_lease is not None

    runtime.document.set_display_width(40)
    for client_message_id in pending_ids[:accepted_count]:
        control.handle_event(TurnInputAcceptedEvent(
            type="turn.input.accepted",
            turn_id="turn_001",
            client_message_id=client_message_id,
        ))
    runtime.document.set_display_width(40)
    visible = fragments_text(runtime.document.fragments(width=40))
    assert visible.count("second query") == 1
    assert visible.count("third query") == 1
    assert all(
        block.turn_id == "turn_001"
        for block in runtime.document.blocks[:accepted_count]
    )

    release_terminal.set()
    await asyncio.wait_for(execution, timeout=0.1)

    application.emit.assert_called_once()
    assert runtime.document.blocks[accepted_count].kind == "notice"
    assert fragments_text(runtime.document.blocks[accepted_count].display_block.fragments) == notice_text
    if accepted_count < 2:
        assert runtime.activity.lease("wait") == wait_lease
        immediate = await runtime.read_message(PromptContext(model="test"))
        assert immediate == "\n".join(("second query", "third query")[accepted_count:])
        assert runtime.bind_submitted_turn("turn_002", immediate)
        assert runtime.document.blocks[-1].turn_id == "turn_002"
    else:
        assert runtime.activity.lease("wait") is None
        assert not runtime.submissions.rejected_steers.active
        assert not runtime.submissions.pending_steers.active
    assert len(runtime.document.blocks) == min(accepted_count + 1, 2) + 1
    assert fragments_text(runtime.document.fragments(width=100)).count(notice_text) == 1
    assert runtime._interrupt_notice is None
    assert fragments_text(runtime.document.fragments(width=100)).count("second query") == 1
    assert fragments_text(runtime.document.fragments(width=100)).count("third query") == 1
    assert runtime.submissions.queued_messages.active
    assert runtime.screen.input.buffer.text == "draft remains editable"
    protocol_client.get_turn_status.assert_not_awaited()

    await runtime.close()


@pytest.mark.anyio
@pytest.mark.parametrize("terminal_status", ("interrupted", "cancelled"))
async def test_ctrl_c_restores_pending_steers_and_tab_queue_after_terminal(
    protocol_client: ProtocolCommandClient,
    terminal_status: str,
) -> None:
    release_terminal = asyncio.Event()
    turn_started = asyncio.Event()

    async def retry_pending(**kwargs):
        return SimpleNamespace(
            committed_ids=(),
            pending_ids=(),
            retry_ids=tuple(kwargs["client_message_ids"]),
            unknown_ids=(),
        )

    async def turn() -> SimpleNamespace:
        turn_started.set()
        await release_terminal.wait()
        control.handle_event(_completed(status=terminal_status, event_seq=3))
        return SimpleNamespace(status=terminal_status)

    protocol_client.reconcile_turn_inputs = AsyncMock(
        side_effect=retry_pending,
    )
    runtime = TuiRuntime()
    application = SimpleNamespace(emit=Mock())
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)
    execution = asyncio.create_task(execute_tui_model_turn(
        application,
        runtime,
        turn(),
        turn_input_control=control,
    ))
    await turn_started.wait()

    buffer = runtime.screen.input.buffer
    for value in ("second query", "third query"):
        buffer.text = value
        buffer.cursor_position = len(value)
        assert runtime.submissions.accept_input(buffer)
    while protocol_client.steer_turn.await_count < 2:
        await asyncio.sleep(0)

    buffer.text = "tab follow up"
    buffer.cursor_position = len(buffer.text)
    runtime.submissions.queue_input(buffer)
    assert buffer.text == ""

    assert runtime.submissions.interrupt_input() is (
        InterruptDisposition.CONSUMED
    )
    application.emit.assert_called_once()
    assert not runtime.submit_pending_steers_after_interrupt

    release_terminal.set()
    await asyncio.wait_for(execution, timeout=0.1)

    application.emit.assert_called_once()
    notice = application.emit.call_args.args[0]
    assert fragments_text(notice.renderable.fragments).startswith(
        "■ Conversation interrupted"
    )
    assert runtime.screen.input.buffer.text == (
        "second query\nthird query\ntab follow up"
    )
    assert runtime.submissions.message_queue.empty()
    assert not runtime.submissions.pending_steers.active
    assert not runtime.submissions.rejected_steers.active
    assert not runtime.submissions.queued_messages.active
    protocol_client.get_turn_status.assert_not_awaited()

    await runtime.close()


@pytest.mark.anyio
async def test_local_interrupt_waits_for_remote_turn_settlement(
    protocol_client: ProtocolCommandClient,
) -> None:
    remote_started = asyncio.Event()
    release_terminal = asyncio.Event()
    turn_started = asyncio.Event()
    turn_cancelled = asyncio.Event()

    async def wait_for_remote(**_kwargs):
        remote_started.set()
        return SimpleNamespace(status="accepted")

    async def turn() -> SimpleNamespace:
        turn_started.set()
        try:
            await release_terminal.wait()
            control.handle_event(_completed(status="interrupted", event_seq=2))
            return SimpleNamespace(status="interrupted")
        finally:
            turn_cancelled.set()

    protocol_client.interrupt_turn = AsyncMock(side_effect=wait_for_remote)
    protocol_client.steer_turn = AsyncMock(
        return_value=SimpleNamespace(status="turn_not_steerable")
    )
    runtime = TuiRuntime()
    application = SimpleNamespace(emit=Mock())
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    _mark_started(control)

    execution = asyncio.create_task(execute_tui_model_turn(
        application,
        runtime,
        turn(),
        turn_input_control=control,
    ))
    await turn_started.wait()
    await runtime.activity.begin_wait()

    assert runtime.submissions.interrupt_input() is (
        InterruptDisposition.CONSUMED
    )
    assert runtime.activity.lease("wait") is None
    assert runtime.screen.activity_block is None
    assert runtime.execution_active
    application.emit.assert_called_once()
    assert not execution.done()
    await remote_started.wait()

    assert not execution.done()
    buffer = runtime.screen.input.buffer
    buffer.text = "next turn"
    buffer.cursor_position = len(buffer.text)
    assert runtime.submissions.accept_input(buffer)
    assert buffer.text == ""
    assert runtime.submissions.queued_messages.active
    assert runtime.submissions.message_queue.empty()
    assert not runtime.submissions.pending_steers.active
    assert "next turn" in fragments_text(
        runtime.screen._queued_fragments(width=80)
    )
    protocol_client.steer_turn.assert_not_awaited()
    await asyncio.sleep(0)
    assert not execution.done()

    release_terminal.set()
    await asyncio.wait_for(execution, timeout=0.1)

    assert turn_cancelled.is_set()
    protocol_client.get_turn_status.assert_not_awaited()
    assert runtime.screen.input.buffer.text == "next turn"
    assert not runtime.submissions.queued_messages.active
    assert runtime.submissions.message_queue.empty()
    assert application.emit.call_count == 1

    await runtime.close()


@pytest.mark.anyio
async def test_interrupt_during_completed_turn_cleanup_displays_immediately(
    protocol_client: ProtocolCommandClient,
) -> None:
    runtime = TuiRuntime()
    application = SimpleNamespace(emit=Mock())
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()), runtime, _State(),
        cid="cid_1", sid="sid_1", turn_id="turn_001", protocol_client=protocol_client,
    )
    cleanup_started = asyncio.Event()
    release_cleanup = asyncio.Event()
    original_close = control.close

    async def close() -> None:
        cleanup_started.set()
        await release_cleanup.wait()
        await original_close()

    async def turn() -> SimpleNamespace:
        await runtime.activity.begin_wait()
        control.handle_event(_completed(status="completed", event_seq=2))
        return SimpleNamespace(status="completed")

    with patch.object(control, "close", new=close):
        execution = asyncio.create_task(execute_tui_model_turn(
            application, runtime, turn(), turn_input_control=control,
        ))
        try:
            await cleanup_started.wait()
            assert runtime.submissions.interrupt_input() is InterruptDisposition.CONSUMED
            application.emit.assert_called_once()
            assert runtime.execution_active
            assert runtime.activity.lease("wait") is None
            protocol_client.interrupt_turn.assert_not_awaited()
            buffer = runtime.screen.input.buffer
            buffer.text = "next after cleanup"
            assert runtime.submissions.accept_input(buffer)
            assert runtime.submissions.message_queue.empty()
        finally:
            release_cleanup.set()
            await asyncio.wait_for(execution, timeout=1.0)
            await runtime.close()

    application.emit.assert_called_once()
    assert buffer.text == "next after cleanup"
    protocol_client.steer_turn.assert_not_awaited()


@pytest.mark.anyio
async def test_interrupt_before_turn_start_dispatches_remote_control_immediately(
    protocol_client: ProtocolCommandClient,
) -> None:
    turn_started = asyncio.Event()
    release_turn_start = asyncio.Event()
    remote_started = asyncio.Event()
    turn_cancelled = asyncio.Event()

    async def interrupt_remote(**_kwargs):
        remote_started.set()
        return SimpleNamespace(status="accepted")

    async def turn() -> SimpleNamespace:
        turn_started.set()
        try:
            await release_turn_start.wait()
            control.handle_event(MarkerEvent(
                type="turn.started",
                turn_id="turn_001",
            ))
            await remote_started.wait()
            control.handle_event(_completed(status="interrupted", event_seq=2))
            return SimpleNamespace(status="interrupted")
        finally:
            turn_cancelled.set()

    protocol_client.interrupt_turn = AsyncMock(side_effect=interrupt_remote)
    runtime = TuiRuntime()
    application = SimpleNamespace(emit=Mock())
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        runtime,
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )
    execution = asyncio.create_task(execute_tui_model_turn(
        application,
        runtime,
        turn(),
        turn_input_control=control,
    ))
    await turn_started.wait()

    assert runtime.submissions.interrupt_input() is (
        InterruptDisposition.CONSUMED
    )
    assert runtime.execution_active
    application.emit.assert_called_once()
    await remote_started.wait()
    assert control.request_interrupt()
    protocol_client.interrupt_turn.assert_awaited_once()
    for _ in range(10):
        await asyncio.sleep(0)
        if execution.done():
            break
    execution_waited_for_start = not execution.done()

    buffer = runtime.screen.input.buffer
    buffer.text = "next after early interrupt"
    buffer.cursor_position = len(buffer.text)
    assert runtime.submissions.accept_input(buffer)
    assert buffer.text == ""
    assert runtime.submissions.queued_messages.active
    assert runtime.submissions.message_queue.empty()
    assert not runtime.submissions.pending_steers.active
    assert "next after early interrupt" in fragments_text(
        runtime.screen._queued_fragments(width=80)
    )

    release_turn_start.set()
    await asyncio.wait_for(execution, timeout=0.1)

    assert execution_waited_for_start
    assert turn_cancelled.is_set()
    protocol_client.interrupt_turn.assert_awaited_once()
    protocol_client.steer_turn.assert_not_awaited()
    assert runtime.screen.input.buffer.text == "next after early interrupt"
    assert not runtime.submissions.queued_messages.active
    assert application.emit.call_count == 1

    await runtime.close()


@pytest.mark.anyio
async def test_interrupt_before_turn_persistence_retries_same_command_identity(
    monkeypatch,
    protocol_client: ProtocolCommandClient,
) -> None:
    interrupt = AsyncMock(side_effect=[
        ProtocolCommandError(
            "turn_not_found",
            "turn is not persisted yet",
            retryable=False,
            details={"status_code": 404},
        ),
        SimpleNamespace(status="accepted"),
    ])
    protocol_client.interrupt_turn = interrupt
    monkeypatch.setattr(
        TuiTurnInputControl,
        "INTERRUPT_PERSISTENCE_RETRY_INTERVAL_SEC",
        0.001,
    )
    monkeypatch.setattr(
        turn_input_session,
        "new_request_id",
        lambda _prefix: "interrupt_request_early",
    )
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        TuiRuntime(),
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )

    assert control.request_interrupt()
    while interrupt.await_count < 2:
        await asyncio.sleep(0)
    await control.close()

    assert interrupt.await_count == 2
    assert interrupt.await_args_list[0] == interrupt.await_args_list[1]
    assert interrupt.await_args_list[0].kwargs["request_id"] == (
        "interrupt_request_early"
    )


@pytest.mark.anyio
async def test_interrupt_persistence_window_waits_for_start_before_retrying(
    monkeypatch,
    protocol_client: ProtocolCommandClient,
) -> None:
    interrupt = AsyncMock(side_effect=[
        ProtocolCommandError(
            "turn_not_found",
            "turn is not persisted yet",
            retryable=False,
            details={"status_code": 404},
        ),
        SimpleNamespace(status="accepted"),
    ])
    protocol_client.interrupt_turn = interrupt
    monkeypatch.setattr(
        TuiTurnInputControl,
        "INTERRUPT_PERSISTENCE_DEADLINE_SEC",
        0.0,
    )
    monkeypatch.setattr(
        turn_input_session,
        "new_request_id",
        lambda _prefix: "interrupt_request_wait_start",
    )
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        TuiRuntime(),
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )

    assert control.request_interrupt()
    while interrupt.await_count < 1:
        await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert interrupt.await_count == 1

    _mark_started(control)
    while interrupt.await_count < 2:
        await asyncio.sleep(0)
    await control.close()

    assert interrupt.await_count == 2
    assert interrupt.await_args_list[0] == interrupt.await_args_list[1]


@pytest.mark.anyio
async def test_turn_start_during_404_response_wakes_same_interrupt_command(
    monkeypatch,
    protocol_client: ProtocolCommandClient,
) -> None:
    request_started = asyncio.Event()
    release_not_found = asyncio.Event()

    async def interrupt_remote(**_kwargs):
        if not request_started.is_set():
            request_started.set()
            await release_not_found.wait()
            raise ProtocolCommandError(
                "turn_not_found",
                "turn was not visible when request started",
                retryable=False,
                details={"status_code": 404},
            )
        return SimpleNamespace(status="accepted")

    interrupt = AsyncMock(side_effect=interrupt_remote)
    protocol_client.interrupt_turn = interrupt
    monkeypatch.setattr(
        TuiTurnInputControl,
        "INTERRUPT_PERSISTENCE_DEADLINE_SEC",
        0.0,
    )
    monkeypatch.setattr(
        turn_input_session,
        "new_request_id",
        lambda _prefix: "interrupt_request_crossed_start",
    )
    control = TuiTurnInputControl(
        SimpleNamespace(attach=_Attachments()),
        TuiRuntime(),
        _State(),
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        protocol_client=protocol_client,
    )

    assert control.request_interrupt()
    await request_started.wait()
    _mark_started(control)
    release_not_found.set()
    while interrupt.await_count < 2:
        await asyncio.sleep(0)
    await control.close()

    assert interrupt.await_count == 2
    assert interrupt.await_args_list[0] == interrupt.await_args_list[1]
