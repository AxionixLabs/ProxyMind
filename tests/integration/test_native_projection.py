# -*- coding: utf-8 -*-

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest

from agent.adapters.protocol.activity_events import TurnActivityProjector
from agent.adapters.protocol.native import NativeOutput
from agent.adapters.protocol.native_callbacks import HostCallbacks
from agent.application.turns.compact_result import CompactEvent
from agent.application.views.progress import ProgressView
from agent.ports import (
    OutputSurfaceContext,
    ResponseIdentity,
)
from frontends.tui.adapters.session import create_tui_output_session
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.rendering.screen.surfaces import context_usage_label
from tests.agent.harness.sessions.test_exit_usage_snapshot import (
    record,
    resumed,
)
from tests.frontends.tui.rendering.frame_scenarios import (
    document_text,
    transcript_text,
)
from protocol.schema import eidos as api


@pytest.fixture
async def native_screen():
    runtime = TuiRuntime()
    runtime.set_execution_active(True)
    context = OutputSurfaceContext(surface_id="surface", cid="c", sid="s", turn_id="logical", agent_id="root")
    output = create_tui_output_session("", context=context, runtime=runtime, animate=False)
    await output.open()
    sink = NativeOutput(
        output, Mock(), ResponseIdentity("logical", 1, 1, 1), {}, {},
        TurnActivityProjector(context, output.activity), set(), source_thread=("thread", AsyncMock()),
    )
    try:
        yield runtime, sink
    finally:
        await sink.close_previews()
        await output.close()
        runtime.set_execution_active(False)
        await runtime.close()


@pytest.mark.anyio
@pytest.mark.parametrize("approve", [True, False])
@pytest.mark.parametrize(("action", "expected"), [
    (dict(type="command", source="unifiedExec", command="echo reviewed", cwd="/tmp"),
     {"type": "command", "source": "unified_exec"}),
    (dict(type="networkAccess", target="test.invalid:443", host="test.invalid", protocol="socks5Tcp", port=443),
     {"type": "network_access", "protocol": "socks5_tcp"}),
])
async def test_native_guardian_denial_is_scoped_and_not_replayed(native_screen, approve, action, expected):
    from protocol.schema import eidos as protocol
    runtime, sink = native_screen
    client = sink.source_thread[1]
    host = Mock()
    host.active_turn = ("thread", "turn")
    host.ask = AsyncMock(return_value={"answers": {"decision": {"answers": ["Approve anyway" if approve else "Keep denied"]}}})
    sink.host = host
    fields = dict(
        threadId="thread", turnId="turn", reviewId="assessment", startedAtMs=12,
        targetItemId="tool", action=action,
    )
    started = protocol.ItemGuardianApprovalReviewStartedNotification(**fields, review={"status": "inProgress"})
    completed = protocol.ItemGuardianApprovalReviewCompletedNotification(
        **fields, completedAtMs=16, decisionSource="agent",
        review=dict(status="denied", riskLevel="medium", userAuthorization="low", rationale="Needs consent"),
    )
    await sink.consume(completed, "other")
    assert not sink.reviews
    for event in (started, started, completed, completed, started):
        await sink.consume(event, "turn")
    host.ask.assert_awaited_once()
    question, = host.ask.await_args.args[0]["questions"]
    assert question["header"] == "Review denied action"
    assert [option["label"] for option in question["options"]] == ["Keep denied", "Approve anyway"]
    if approve:
        client.request.assert_awaited_once()
        method, payload = client.request.await_args.args
        assert method == "thread/approveGuardianDeniedAction"
        assert payload["threadId"] == "thread"
        assert expected.items() <= payload["event"]["action"].items()
        assert payload["event"]["id"] == "assessment"
    else:
        client.request.assert_not_awaited()
    client.turn_start.assert_not_awaited()


@pytest.mark.anyio
async def test_command_burst_refreshes_the_latest_line_and_stops_at_completion(native_screen, tmp_path):
    runtime, sink = native_screen
    item = api.ThreadItem.model_validate({
        "type": "commandExecution", "id": "command", "command": "pytest",
        "commandActions": [], "cwd": str(tmp_path), "processId": "123", "status": "inProgress",
    })
    await sink.project_item(item, completed=False)
    event = api.CommandExecutionOutputDeltaNotification(
        thread_id="thread", turn_id="turn", item_id="command", delta="collecting\n",
    )
    await sink.consume(event, "turn")
    assert "collecting" in document_text(runtime.document)
    for delta in ("\x1b[3", "2mrunning 1", "0 ", "cases\x1b[0m\n"):
        await sink.consume(event.model_copy(update={"delta": delta}), "turn")
    pending = sink.commands["command"].pending
    assert pending is not None
    await asyncio.wait_for(pending, timeout=2)
    screen = document_text(runtime.document)
    assert "running 10 cases" in screen and "[32m" not in screen and "[0m" not in screen
    await sink.consume(event.model_copy(update={"delta": "obsolete"}), "turn")
    pending = sink.commands["command"].pending
    assert pending is not None
    item.root.status = api.CommandExecutionStatus.completed
    item.root.aggregated_output = "10 passed"
    await sink.project_item(item, completed=True)
    await sink.consume(event, "turn")
    assert pending.cancelled() and not sink.commands
    assert "10 passed" in document_text(runtime.document)
    assert "obsolete" not in repr(sink.transcript.mock_calls)


@pytest.mark.anyio
async def test_pending_command_previews_do_not_survive_turn_completion():
    sink = NativeOutput(AsyncMock(), Mock(), Mock(), {}, {}, AsyncMock(), set())
    for key in ("first", "second"):
        for delta in ("start\n", "next\n"):
            await sink.consume(api.CommandExecutionOutputDeltaNotification(
                thread_id="thread", turn_id="turn", item_id=key, delta=delta,
            ), "turn")
    pending = [preview.pending for preview in sink.commands.values()]
    await sink.finish(api.Turn(id="turn", status="interrupted", items=[]))
    assert not sink.commands
    assert len(pending) == 2 and all(task and task.cancelled() for task in pending)
    assert sink.output.presentation.emit.await_count == 2
    sink.transcript.append.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("live", [False, True])
async def test_sky_script_has_one_record_after_native_turn_reconciliation(native_screen, live):
    runtime, sink = native_screen
    args = {"title": "Inspecting window", "code": "await target.observe()"}
    item = {"type": "mcpToolCall", "server": "cua_repl", "tool": "js", "id": "sky", "arguments": args}
    done = api.ThreadItem.model_validate({
        **item, "status": "completed", "result": {"content": [{"type": "text", "text": "Observed"}]},
    })
    if live:
        started = api.ThreadItem.model_validate({**item, "status": "inProgress"})
        await sink.project_item(started, completed=False)
        assert "Inspecting window · Running" in document_text(runtime.document)
        await sink.project_item(done, completed=True)
    await sink.finish(api.Turn(id="turn", status="completed", items=[done]))
    entries = sink.transcript.append.call_args_list
    assert [entry.args[0] for entry in entries] == ["tool.started", "tool.completed"]
    assert all(entry.kwargs["payload"]["name"] == "cua_repl_js" for entry in entries)
    screen = document_text(runtime.document)
    assert screen.count("Inspecting window · Completed") == 1
    assert "Running" not in screen and "Using computer" not in screen
    assert "Observed" in transcript_text(runtime.document)


@pytest.mark.anyio
@pytest.mark.parametrize("live", [False, True])
async def test_native_search_and_image_view_have_one_visible_record_per_call(native_screen, live):
    runtime, sink = native_screen
    items = [
        api.ThreadItem.model_validate({
            "type": "webSearch", "id": "search", "query": "first",
            "action": {"type": "search", "queries": ["first", "second"]},
            "results": [{"opaque": "do-not-copy"}],
        }),
        api.ThreadItem.model_validate({"type": "imageView", "id": "image", "path": "/tmp/test.png"}),
        api.ThreadItem.model_validate({
            "type": "imageGeneration", "id": "draw", "status": "completed", "savedPath": "/tmp/draw.png",
            "result": "do-not-copy",
        }),
    ]
    if live:
        for item in items:
            scope = {"item": item, "thread_id": "thread", "turn_id": "turn"}
            await sink.consume(api.ItemStartedNotification(**scope, started_at_ms=1), "turn")
            await sink.consume(api.ItemCompletedNotification(**scope, completed_at_ms=2), "turn")
    result = await sink.finish(api.Turn(id="turn", status="completed", items=items))
    assert not result.assistant_text
    entries = sink.transcript.append.call_args_list
    assert [entry.args[0] for entry in entries] == ["tool.started", "tool.completed"] * 3
    assert entries[1].kwargs["payload"]["arguments"] == {"queries": ["first", "second"]}
    assert entries[3].kwargs["payload"]["arguments"] == {"path": "/tmp/test.png"}
    assert "do-not-copy" not in repr(entries)
    screen = document_text(runtime.document)
    assert "Searched the web for first, second" in screen
    assert "Viewed image test.png" in screen
    assert "Generated image draw.png" in screen
    assert "/tmp/draw.png" in transcript_text(runtime.document)
    assert "/tmp/" not in screen and "view_image" not in screen and "web_search" not in screen
    assert "/tmp/test.png" in transcript_text(runtime.document)


@pytest.mark.anyio
@pytest.mark.parametrize(("action", "label"), [
    ({"type": "openPage", "url": "https://example.com"}, "Opened https://example.com"),
    ({"type": "openPage"}, "Opened page"),
    ({"type": "findInPage", "url": "https://example.com", "pattern": "Title"}, "Searched for 'Title' in https://example.com"),
    ({"type": "findInPage", "pattern": "Title"}, "Searched for 'Title'"),
    ({"type": "findInPage"}, "Searched page"),
])
async def test_native_web_navigation_preserves_the_action_and_target(native_screen, action, label):
    runtime, sink = native_screen
    item = api.ThreadItem.model_validate({"type": "webSearch", "id": "web", "action": action, "query": ""})
    await sink.project_item(item, completed=True)
    assert sink.transcript.append.call_args.kwargs["payload"]["arguments"]["action"] == action["type"]
    assert label in document_text(runtime.document)


@pytest.mark.anyio
async def test_public_summary_title_is_scoped_transient_and_never_uses_raw_reasoning(native_screen):
    runtime, sink = native_screen
    item = api.ThreadItem.model_validate({"type": "reasoning", "id": "r", "content": ["**raw**"]})
    scope = {"thread_id": "thread", "turn_id": "turn"}

    def activity():
        block = runtime.screen.activity_block
        return "".join(text for _, text in block.fragments) if block else ""

    await sink.activity.request_model_wait("initial")
    await sink.consume(api.ItemStartedNotification(**scope, item=item, started_at_ms=1), "turn")
    await sink.consume(api.ReasoningTextDeltaNotification(
        **scope, item_id="r", content_index=0, delta="**raw**",
    ), "turn")
    event = api.ReasoningSummaryTextDeltaNotification(
        **scope, item_id="r", summary_index=0, delta="**Checking ",
    )
    for field in ("turn_id", "thread_id", "item_id"):
        await sink.consume(event.model_copy(update={field: "stale", "delta": "**foreign**"}), "turn")
    assert "Thinking" in activity()
    await sink.consume(event, "turn")
    await sink.consume(event.model_copy(update={"delta": "tests**\n\nbody"}), "turn")
    assert "Checking tests" in activity() and "body" not in activity()
    await sink.consume(api.ReasoningSummaryPartAddedNotification(**scope, item_id="r", summary_index=1), "turn")
    await sink.consume(event.model_copy(update={"delta": "**old**"}), "turn")
    assert "Thinking" in activity()
    await sink.consume(event.model_copy(update={"summary_index": 1, "delta": "**Finishing**"}), "turn")
    assert "Finishing" in activity()
    await sink.consume(api.ItemCompletedNotification(**scope, item=item, completed_at_ms=2), "turn")
    await sink.consume(event.model_copy(update={"delta": "**late**"}), "turn")
    assert "Thinking" in activity()
    assert not document_text(runtime.document)
    sink.transcript.append.assert_not_called()


def _usage(api, count: int):
    usage = {
        "inputTokens": count - 100, "outputTokens": 100, "totalTokens": count,
        "cachedInputTokens": 0, "reasoningOutputTokens": 0,
    }
    return api.ThreadTokenUsageUpdatedNotification.model_validate({
        "threadId": "thread", "turnId": "physical",
        "tokenUsage": {"last": usage, "total": usage, "modelContextWindow": 100_000},
    })


@pytest.mark.anyio
@pytest.mark.parametrize("confirmed", [True, False])
async def test_native_usage_previews_only_the_active_turn_and_commits_once(record, confirmed):
    session, resources = await resumed(record)
    runtime = TuiRuntime()
    runtime.bind_context_usage(session.context_usage)
    session.observe_kernel_turn(record.cid, record.sid, "logical", terminal=False)
    ctx = SimpleNamespace(
        cid=record.cid, sid=record.sid, turn_id="logical", session_state=session, model="local",
    )
    sink = NativeOutput(
        AsyncMock(), Mock(), Mock(), {}, {}, AsyncMock(), set(),
        source_thread=("thread", AsyncMock()), host=HostCallbacks(ctx, {}, None),
    )
    event = _usage(api, 56_000)
    for field in ("turn_id", "thread_id"):
        await sink.consume(event.model_copy(update={field: "stale"}), "physical")
    assert not sink.usage
    assert session.context_usage.view.record == record
    await sink.consume(_usage(api, 34_000), "physical")
    assert runtime.screen.context_usage_label == "75% context left"
    await sink.consume(event, "physical")
    await sink.consume(event, "physical")
    assert runtime.screen.context_usage_label == "50% context left"
    resources.store.save_context_usage.assert_not_called()
    session.observe_kernel_turn(record.cid, record.sid, "logical", terminal=True)
    session.finish_context_usage(record.cid, record.sid, "logical", confirmed=confirmed)
    current = session.context_usage.view.record
    if confirmed:
        assert current.event_seq == record.event_seq + 1 and current.turn_id == "logical"
        assert current.total_token_usage.total_tokens == 56_000
        resources.store.save_context_usage.assert_called_once_with(current)
    else:
        assert current == record
        assert runtime.screen.context_usage_label == "91% context left"
        resources.store.save_context_usage.assert_not_called()
    await sink.consume(_usage(api, 78_000), "physical")
    assert session.context_usage.view.record == current
    await session.end(reason="exit")
    assert session.take_exit_snapshot().record == current
    await runtime.close()


@pytest.mark.anyio
async def test_exit_does_not_commit_unsettled_usage(record):
    session, resources = await resumed(record)
    session.observe_kernel_turn(record.cid, record.sid, "unsettled", terminal=False)
    session.preview_context_usage(
        record.cid, record.sid, "unsettled", model="local", window=100_000,
        last=56_000, total=record.total_token_usage,
    )
    assert session.context_usage.view.record != record
    await session.end(reason="exit")
    assert session.take_exit_snapshot().record == record
    resources.store.save_context_usage.assert_not_called()


@pytest.mark.anyio
async def test_manual_compaction_invalidates_only_the_old_context_percentage(record):
    session, resources = await resumed(record)
    event = CompactEvent("completed", cid=record.cid, sid=record.sid, turn_id="compact")
    session.record_compaction(replace(event, sid="other"))
    session.record_compaction(replace(event, status="failed"))
    assert session.context_usage.view.record == record
    session.record_compaction(replace(event, status="started"))
    session.record_compaction(event)
    session.record_compaction(event)
    current = session.context_usage.view.record
    assert current.last_total_tokens is None and current.usage_source == "unknown"
    assert current.total_token_usage == record.total_token_usage
    assert context_usage_label(session.context_usage.view) == ""
    resources.store.save_context_usage.assert_called_once_with(current)


@pytest.mark.anyio
async def test_manual_compaction_does_not_invalidate_a_fresh_usage_event(record):
    session, resources = await resumed(record)
    started = CompactEvent("started", cid=record.cid, sid=record.sid)
    session.record_compaction(started)
    estimate = replace(
        record, event_seq=record.event_seq + 1, usage_source="estimate", last_total_tokens=13_000,
    )
    session.record_context_usage(estimate)
    session.record_compaction(replace(started, status="completed", turn_id="compact"))
    assert session.context_usage.view.record == estimate
    resources.store.save_context_usage.assert_called_once_with(estimate)


@pytest.mark.anyio
async def test_native_terminal_poll_is_scoped_coalesced_and_hides_stdin():
    sink = NativeOutput(
        AsyncMock(), Mock(), Mock(), {}, {}, AsyncMock(), set(),
        source_thread=("thread", AsyncMock()), pending_commands={"command": "123"},
    )
    event = api.TerminalInteractionNotification(
        thread_id="thread", turn_id="turn", item_id="command", process_id="123", stdin="",
    )
    for field in ("thread_id", "turn_id", "item_id", "process_id"):
        await sink.consume(event.model_copy(update={field: "stale"}), "turn")
    sink.activity.terminal_wait_started.assert_not_awaited()
    await sink.consume(event, "turn")
    await sink.consume(event, "turn")
    sink.activity.terminal_wait_started.assert_awaited_once()
    await sink.consume(event.model_copy(update={"stdin": "secret-token"}), "turn")
    sink.activity.terminal_wait_completed.assert_awaited_once()
    assert sink.activity.terminal_wait_completed.await_args == sink.activity.terminal_wait_started.await_args
    view = sink.output.presentation.emit.await_args.args[0]
    assert isinstance(view, ProgressView) and view.item_id == event.item_id
    assert "Interacted" in view.text
    assert "secret-token" not in repr((sink.output.mock_calls, sink.activity.mock_calls, sink.progress))
    await sink.consume(event, "turn")
    await sink.consume(api.CommandExecutionOutputDeltaNotification(
        thread_id="thread", turn_id="turn", item_id="command", delta="resumed",
    ), "turn")
    starts = sink.activity.terminal_wait_started.await_args_list
    assert len(starts) == 2 and starts[0] != starts[1]
    assert sink.activity.terminal_wait_completed.await_args_list == starts
    sink.transcript.append.assert_not_called()


@pytest.mark.anyio
async def test_native_terminal_wait_leaves_tui_on_input_and_command_completion(tmp_path):
    runtime = TuiRuntime()
    runtime.set_execution_active(True)
    context = OutputSurfaceContext(surface_id="surface", cid="c", sid="s", turn_id="logical", agent_id="root")
    output = create_tui_output_session("", context=context, runtime=runtime, animate=False)
    await output.open()
    sink = NativeOutput(
        output, Mock(), ResponseIdentity("logical", 1, 1, 1), {}, {},
        TurnActivityProjector(context, output.activity), set(), source_thread=("thread", AsyncMock()),
    )
    item = api.ThreadItem.model_validate({
        "type": "commandExecution", "id": "command", "command": "sleep 30",
        "commandActions": [], "cwd": str(tmp_path), "processId": "123", "status": "inProgress",
    })
    poll = api.TerminalInteractionNotification(
        thread_id="thread", turn_id="turn", item_id="command", process_id="123", stdin="",
    )

    def activity() -> str:
        block = runtime.screen.activity_block
        return "".join(text for _, text in block.fragments) if block else ""

    try:
        await sink.project_item(item, completed=False)
        await sink.consume(poll, "turn")
        assert "Waiting for background terminal" in activity()
        await sink.consume(poll.model_copy(update={"stdin": "secret-token"}), "turn")
        assert "Waiting for background terminal" not in activity()
        assert "Interacted with background terminal" in document_text(runtime.document)
        assert "secret-token" not in document_text(runtime.document)
        await sink.consume(poll, "turn")
        assert "Waiting for background terminal" in activity()
        item.root.status = api.CommandExecutionStatus.completed
        await sink.project_item(item, completed=True)
        await sink.consume(poll, "turn")
        assert "Waiting for background terminal" not in activity()
    finally:
        await output.close()
        runtime.set_execution_active(False)
        await runtime.close()
