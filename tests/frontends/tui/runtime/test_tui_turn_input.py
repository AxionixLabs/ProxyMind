# -*- coding: utf-8 -*-

"""验证 TUI 输入到 Turn 启动、取消和恢复的状态转换。

这些场景共享同一输入状态机，维持整体可保留并发转换的顺序约束。
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest

from agent.ports.conversation import LocalSessionsPort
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
def protocol_client() -> LocalSessionsPort:
    client = Mock(spec=LocalSessionsPort)
    client.steer = AsyncMock(return_value=None)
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
async def test_interrupt_cancels_local_execution_once_in_every_phase(
    protocol_client: LocalSessionsPort,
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
            _mark_started(control)
        if phase == "settled":
            control.handle_event(_completed())
        assert control.request_interrupt()
        assert control.request_interrupt()
        await asyncio.sleep(0)
        cancel.assert_called_once_with()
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
    protocol_client: LocalSessionsPort,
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
    protocol_client: LocalSessionsPort,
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

    protocol_client.steer.assert_not_awaited()
    queued = runtime.submissions.queued_messages.pop_next()
    assert queued is not None
    assert queued.value == submission.value
    assert queued.client_message_id == submission.client_message_id
    assert queued.payload_bound
    await control.close()


@pytest.mark.anyio
async def test_interrupt_phase_stops_queued_steers_before_terminal(
    protocol_client: LocalSessionsPort,
) -> None:
    first_steer_started = asyncio.Event()

    async def wait_for_cancel(*_args):
        first_steer_started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    protocol_client.steer = AsyncMock(side_effect=wait_for_cancel)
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
    control.bind_local_execution(Mock())
    await asyncio.wait_for(first_steer_started.wait(), timeout=1)

    assert control.request_interrupt()
    assert control.phase is TurnInputPhase.INTERRUPTING
    await asyncio.sleep(0)
    assert protocol_client.steer.await_count == 1

    control.handle_event(_completed(status="interrupted", event_seq=2))
    assert control.phase is TurnInputPhase.INTERRUPTED_SETTLED
    await control.close()

    assert control.phase is TurnInputPhase.CLOSED
    assert protocol_client.steer.await_count == 1
    await runtime.close()


@pytest.mark.anyio
async def test_steer_requests_wait_for_matching_turn_start(
    protocol_client: LocalSessionsPort,
) -> None:
    steer = AsyncMock(return_value=True)
    protocol_client.steer = steer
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

    _mark_started(control, "turn_other")
    await asyncio.sleep(0)
    steer.assert_not_awaited()

    _mark_started(control)
    assert control.submit(_submission("ready"), False)
    await asyncio.sleep(0)
    assert steer.await_count == 2
    await control.close()

    assert [
        call.args[3].text
        for call in steer.await_args_list
    ] == ["too early", "ready"]


@pytest.mark.anyio
async def test_continuation_activation_preserves_local_steer_fifo(
    protocol_client: LocalSessionsPort,
) -> None:
    steer = AsyncMock(return_value=True)
    protocol_client.steer = steer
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
    await asyncio.sleep(0)
    assert steer.await_count == 2
    await control.close()

    assert [
        call.args[3].client_message_id
        for call in steer.await_args_list
    ] == ["message_first_local", "message_second_local"]


@pytest.mark.anyio
async def test_unsettled_continuation_retains_sent_steer_as_uncertain(
    protocol_client: LocalSessionsPort,
) -> None:
    steer = AsyncMock(return_value=None)
    protocol_client.steer = steer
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
    await asyncio.sleep(0)
    assert steer.await_count == 1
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
async def test_uncommitted_input_retries_before_tab_queue_after_completion(
    protocol_client: LocalSessionsPort,
) -> None:
    steer = AsyncMock(return_value=False)
    protocol_client.steer = steer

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

    assert runtime.submissions.rejected_steers.active
    assert runtime.submissions.queued_messages.active

    sent = steer.await_args.args[3]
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
async def test_completed_enter_can_be_restored_after_local_rejection(
    protocol_client: LocalSessionsPort,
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
    protocol_client.steer.return_value = False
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
    protocol_client: LocalSessionsPort,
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
    protocol_client: LocalSessionsPort,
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
    protocol_client: LocalSessionsPort,
) -> None:
    protocol_client.steer = AsyncMock(
        return_value=False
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
    protocol_client: LocalSessionsPort,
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
    protocol_client: LocalSessionsPort,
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
    protocol_client: LocalSessionsPort,
) -> None:
    steer = AsyncMock(return_value=None)
    protocol_client.steer = steer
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
    await asyncio.sleep(0)
    assert steer.await_count == 1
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
    protocol_client: LocalSessionsPort,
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
