# -*- coding: utf-8 -*-

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
    call,
    patch,
)

import pytest

from composition import ApplicationHost
from agent.domain.transcripts import TranscriptEntry
from agent.application.turns.compact_result import CompactEvent
from agent.harness.process_resources import ProcessResourceOwner
from agent.harness.sessions.conversation import ConversationState
from agent.harness.sessions.root import RootConversationSession
from agent.domain.policies import preset_permissions
from agent.ports import TurnSessionContextPort
from agent.ports.conversation import ConfirmedTurn
from agent.protocol.commands import TurnCoordinates
from agent.protocol.context_usage import (
    ContextUsageRecord,
    SessionTokenUsageRecord,
)
from agent.stores.sessions import normalize_workspace
from infrastructure.persistence.conversation_history import LocalConversationHistory
from agent.harness.workspace_runtime import WorkspaceRuntimeOwner
from agent.harness.mcp.owner import McpRuntimeOwner
from infrastructure.config.session import ConfigSession
from infrastructure.config.settings_session import SettingsSession
from infrastructure.config.preferences import Preferences
from infrastructure.config.store import ConfigStore
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.features.resume import resume_history_session
from tests.fixtures import public_identifiers as published


def _root_session(
    state: ConversationState | None = None,
    *,
    transcript_entries: tuple[TranscriptEntry, ...] = (),
) -> tuple[RootConversationSession, SimpleNamespace]:
    transcript = SimpleNamespace(open=Mock(), append=Mock(), close=Mock())
    store = SimpleNamespace(
        ttl_ms=1000,
        max_items=10,
        touch_session=Mock(),
        load_context_usage=Mock(return_value=None),
        save_context_usage=Mock(return_value=True),
        rename_session=Mock(return_value={"title": "Review current changes"}),
        archive_session=Mock(return_value={"status": "archived"}),
        unarchive_session=Mock(return_value={"status": "active"}),
    )
    javascript_cleanup = AsyncMock()
    desktop_cleanup = AsyncMock()
    event_close = AsyncMock()

    async def fresh_preferences(_ttl_sec):
        return {"primary": {"model": "test-model"}}

    async def await_cleanup(awaitable):
        return await awaitable

    history = LocalConversationHistory(
        store,
        existing_transcript_path_for=lambda _sid: (
            "D:/sessions/session.jsonl" if transcript_entries else ""
        ),
        transcript_entries_for=lambda _path: transcript_entries,
    )
    session = RootConversationSession(
        history,
        workspace=lambda: "D:/workspace",
        permissions=lambda: preset_permissions("auto"),
        preference_config=lambda: {"primary": {"model": "test-model"}},
        fresh_preferences=fresh_preferences,
        output_record_path="D:/logs/output.log",
        transcript_factory=Mock(return_value=transcript),
        transcript_path_for=lambda _sid: "D:/sessions/session.jsonl",
        javascript_session_cleanup=javascript_cleanup,
        desktop_session_cleanup=desktop_cleanup,
        event_session_close=event_close,
        await_cleanup=await_cleanup,
    )
    if state is not None:
        session._state = state
    return session, SimpleNamespace(
        transcript=transcript,
        store=store,
        javascript_cleanup=javascript_cleanup,
        desktop_cleanup=desktop_cleanup,
        event_close=event_close,
    )


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["completed", "failed", "unknown"])
async def test_manual_compaction_tracks_kernel_status_without_stream_cursor(status):
    session, resources = _root_session()
    cid, sid = "cid_test_12345678", "sid_test_1_abcdef"
    await session.bind(cid, sid)
    session.observe_kernel_turn(cid, sid, "turn", terminal=True)
    started = CompactEvent(status="started", cid=cid, sid=sid)
    session.record_compaction(started)
    session.record_compaction(replace(started, sid="other", status="completed"))
    session.record_compaction(replace(started, trigger="automatic", phase="pre_turn", status="completed"))
    assert session._manual_compaction_pending
    session.record_compaction(replace(started, status=status, turn_id="compact-turn", item_id="compact-item"))
    await session.end(reason="exit")
    assert session.take_exit_snapshot().execution_settled is (status != "unknown")
    resources.transcript.append.assert_called_once_with("session.ended", actor="system", payload={"reason": "exit"})


@pytest.mark.anyio
async def test_root_context_usage_survives_turn_and_restores_only_target_session() -> None:
    session, resources = _root_session()
    metadata = session.snapshot()
    record = ContextUsageRecord(
        **metadata, turn_id="turn_1", event_seq=12, presentation_epoch=1,
        model_context_window=100_000, last_total_tokens=20_000,
        total_token_usage=SessionTokenUsageRecord(250_000, 240_000, 140_000, 0, 10_000, None, 1, 0),
        usage_source="provider", model="test-model", route="responses",
    )
    views = []
    session.context_usage.subscribe(views.append)
    await session.begin_turn()
    session.record_context_usage(record)
    await session.begin_turn()
    assert session.context_usage.view.record == record
    session.record_context_usage(replace(record, sid="other", event_seq=99))
    session.record_context_usage(record)
    resources.store.save_context_usage.assert_called_once_with(record)
    await session.reset()
    assert session.context_usage.view.status == "initial"
    assert session.context_usage.view.record is None
    resources.store.load_context_usage.return_value = record
    await session.bind(record.cid, record.sid)
    assert session.context_usage.view.record == record
    assert views[-1].status == "known"
    resources.store.load_context_usage.assert_called_once_with(record.cid, record.sid)
    resources.store.save_context_usage.assert_called_once_with(record)
    resources.store.load_context_usage.return_value = None
    await session.bind("cid_fork_12345678", "sid_fork_1_abcdef", source="fork")
    assert session.context_usage.view.status == "unknown"
    assert session.context_usage.view.record is None
    await session.end(reason="exit")
    count = len(views)
    await session.reset()
    assert len(views) == count


def test_controller_rebuilds_workspace_tools_after_runtime_replacement(
    tmp_path,
) -> None:
    controller = ApplicationHost.__new__(ApplicationHost)
    controller.history_workspace = str(tmp_path / "previous")
    controller.workspace_runtime = SimpleNamespace(replace=Mock())
    controller.execution = SimpleNamespace(
        rebuild_client_registry=Mock(), external_mcp=SimpleNamespace(reset=Mock()),
    )

    workspace = ApplicationHost.set_history_workspace(
        controller,
        tmp_path / "current",
    )

    normalized = controller.workspace_runtime.replace.call_args.args[0]
    assert workspace == normalized
    assert controller.history_workspace == normalized
    controller.execution.external_mcp.reset.assert_called_once_with()
    controller.execution.rebuild_client_registry.assert_called_once_with()


def test_application_host_exposes_turn_session_context_port() -> None:
    controller = ApplicationHost.__new__(ApplicationHost)
    controller.activity = SimpleNamespace(enabled=False)
    controller.history_workspace = "D:/workspace"
    controller.hook_startup_warnings = ()

    assert isinstance(controller, TurnSessionContextPort)
    assert controller.animate is False


@pytest.mark.anyio
async def test_resume_commits_workspace_after_session_close_and_before_history_touch():
    session, resources = _root_session(ConversationState(
        cid="cid_test_12345678", sid="sid_test_1_abcdef",
    ))
    workspace = ["D:/previous"]
    session._workspace = lambda: workspace[0]
    timeline = []

    async def on_close(*args, **kwargs):
        timeline.append(("close", workspace[0]))

    def commit():
        workspace[0] = "D:/target"
        timeline.append(("commit", workspace[0]))

    resources.event_close.side_effect = on_close
    resources.store.touch_session.side_effect = lambda **kw: timeline.append(("touch", kw["workspace"]))
    await session.resume(
        {"cid": "cid_next_12345678", "sid": "sid_next_1_abcdef"},
        workspace_change=SimpleNamespace(commit=commit),
    )
    assert timeline == [("close", "D:/previous"), ("commit", "D:/target"), ("touch", "D:/target")]


@pytest.mark.anyio
async def test_resume_read_failure_preserves_old_session_and_workspace():
    session, resources = _root_session(ConversationState(
        cid="cid_test_12345678", sid="sid_test_1_abcdef",
    ))
    session._history.read_transcript = Mock(side_effect=OSError("unreadable transcript"))
    change = SimpleNamespace(commit=Mock())
    with pytest.raises(OSError, match="unreadable transcript"):
        await session.resume(
            {"cid": "cid_next_12345678", "sid": "sid_next_1_abcdef"},
            workspace_change=change,
        )
    assert session.sid == "sid_test_1_abcdef"
    change.commit.assert_not_called()
    resources.event_close.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("fail_preparation", [False, True])
async def test_cross_project_resume_publishes_all_prepared_dependencies(tmp_path, fail_preparation):
    launch = tmp_path / "launch"
    target = tmp_path / "target"
    launch.mkdir()
    (target / published.DEFAULT_HOME).mkdir(parents=True)
    (target / published.DEFAULT_HOME / "config.toml").write_text(
        'approval_policy = "never"\n[features]\nsubagents = true\n[agents]\nmax_depth = 3\n', encoding="utf-8",
    )
    config = ConfigSession(ConfigStore(tmp_path / "config.toml"), workspace=launch)
    decision = config.resolve(workspace=target).project_trust
    config.set_project_trust(decision, "trusted", workspace=target)
    host = ApplicationHost.__new__(ApplicationHost)
    catalog = AsyncMock(return_value=())
    host.local_sessions = SimpleNamespace(runtime=SimpleNamespace(list_skills=catalog))
    host.file_search = Mock()
    host.history_workspace = normalize_workspace(launch)
    host.settings = SettingsSession(config, Preferences(config), preset_permissions("auto"))
    host.javascript_execution = SimpleNamespace()
    host.desktop_execution = SimpleNamespace()
    host.approval_coordinator = SimpleNamespace()
    host.runtime_services = SimpleNamespace(
        create_client_tool_registry=Mock(side_effect=ValueError("bad registry") if fail_preparation else None),
    )
    host.execution = SimpleNamespace(
        activate_client_registry=Mock(), external_mcp=McpRuntimeOwner(None),
    )
    codings = []

    def create_coding(**kwargs):
        coding = SimpleNamespace(
            root=kwargs["root"], user_shell=SimpleNamespace(), close=AsyncMock(),
            running_exec_sessions=AsyncMock(return_value={"items": []}),
        )
        codings.append(coding)
        return coding

    host.workspace_runtime = WorkspaceRuntimeOwner(
        launch, application_layout=None, coding_factory=create_coding,
        execution_policy_factory=lambda **kw: SimpleNamespace(root=kw["workspace_root"]),
        image_reader_factory=lambda root: SimpleNamespace(root=root),
    )
    conversation, root_resources = _root_session(ConversationState(
        cid="cid_test_12345678", sid="sid_test_1_abcdef",
    ))
    conversation._workspace = lambda: host.history_workspace
    host.conversation = conversation

    async def await_cleanup(operation):
        return await operation

    host.lifecycle = SimpleNamespace(await_cleanup=await_cleanup, request_stop=Mock())
    runtime = TuiRuntime()
    runtime.select_menu = AsyncMock(return_value="session")
    runtime.replace_transcript = Mock(wraps=runtime.replace_transcript)
    host.frontend = SimpleNamespace(runtime=runtime)
    record = {"cid": "cid_next_12345678", "sid": "sid_next_1_abcdef", "workspace": str(target)}
    try:
        if fail_preparation:
            with pytest.raises(ValueError, match="bad registry"):
                await resume_history_session(host, record)
            assert host.history_workspace == normalize_workspace(launch)
            catalog.assert_not_awaited()
            assert config.workspace == launch
            assert conversation.sid == "sid_test_1_abcdef"
            root_resources.event_close.assert_not_awaited()
            runtime.replace_transcript.assert_not_called()
            codings[1].close.assert_awaited_once()
            codings[0].close.assert_not_awaited()
        else:
            assert await resume_history_session(host, record)
            assert host.history_workspace == normalize_workspace(target)
            catalog.assert_awaited_once_with(str(host.history_workspace))
            assert config.workspace == target
            assert config.launch_directory == launch
            assert host.settings.permissions.approval_policy == "never"
            assert host.features.subagents
            assert host.workspace_runtime.coding is codings[1]
            assert host.agent_settings.max_depth == 3
            host.execution.activate_client_registry.assert_called_once()
            root_resources.event_close.assert_awaited_once()
            assert root_resources.store.touch_session.call_args.kwargs["workspace"] == normalize_workspace(target)
            runtime.replace_transcript.assert_called_once()
            codings[0].close.assert_awaited_once()
            assert runtime.input_model.workspace_root == target
    finally:
        await host.workspace_runtime.close()


def test_root_session_applies_title_only_to_current_coordinates() -> None:
    session, resources = _root_session(ConversationState(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
    ))

    assert session.update_title(
        "cid_test_12345678",
        "sid_test_1_abcdef",
        "Review current changes",
        source="stream",
    )
    resources.store.rename_session.assert_called_once_with(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
        title="Review current changes",
    )

    assert not session.update_title(
        "cid_stale_12345678",
        "sid_stale_1_abcdef",
        "Stale title",
        source="stream",
    )
    resources.store.rename_session.assert_called_once_with(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
        title="Review current changes",
    )


def test_controller_keeps_workspace_when_runtime_replacement_fails(
    tmp_path,
) -> None:
    controller = ApplicationHost.__new__(ApplicationHost)
    previous = str(tmp_path / "previous")
    controller.history_workspace = previous
    controller.workspace_runtime = SimpleNamespace(
        replace=Mock(side_effect=RuntimeError("replace failed")),
    )
    controller.execution = SimpleNamespace(rebuild_client_registry=Mock())

    with pytest.raises(RuntimeError, match="replace failed"):
        ApplicationHost.set_history_workspace(controller, tmp_path / "current")

    assert controller.history_workspace == previous
    controller.execution.rebuild_client_registry.assert_not_called()


@pytest.mark.anyio
async def test_controller_closes_shared_resources_in_order() -> None:
    timeline = []
    async def step(name):
        timeline.append(name)

    resources = ProcessResourceOwner(
        close_subscription=lambda: step("subscription"),
        cancel_service_startup=lambda: step("service_startup"),
        close_approvals=lambda: step("approvals"),
        close_javascript=lambda: step("javascript"),
        close_desktop=lambda: step("desktop"),
        close_workspace=lambda: step("workspace_runtime"),
        close_execution=lambda: step("execution"),
        close_service=lambda: step("service_runtime"),
        observe_failure=Mock(),
    )

    await resources.close()

    assert timeline == [
        "subscription",
        "service_startup",
        "approvals",
        "javascript",
        "desktop",
        "workspace_runtime",
        "execution",
        "service_runtime",
    ]


@pytest.mark.anyio
async def test_process_resources_finish_cleanup_then_retry_only_failed_steps() -> None:
    timeline = []
    observe_failure = Mock()
    startup_error = RuntimeError("startup cleanup failed")
    desktop_error = OSError("desktop cleanup failed")

    async def step(name):
        timeline.append(name)
        if name == "service_startup" and timeline.count(name) == 1:
            raise startup_error
        if name == "desktop" and timeline.count(name) <= 2:
            raise desktop_error

    resources = ProcessResourceOwner(
        close_subscription=lambda: step("subscription"),
        cancel_service_startup=lambda: step("service_startup"),
        close_approvals=lambda: step("approvals"),
        close_javascript=lambda: step("javascript"),
        close_desktop=lambda: step("desktop"),
        close_workspace=lambda: step("workspace_runtime"),
        close_execution=lambda: step("execution"),
        close_service=lambda: step("service_runtime"),
        observe_failure=observe_failure,
    )

    with pytest.raises(ExceptionGroup) as caught:
        await resources.close()
    assert caught.value.exceptions == (startup_error, desktop_error)
    assert observe_failure.call_args_list == [
        call("service_startup", startup_error),
        call("desktop", desktop_error),
    ]
    assert timeline == [
        "subscription",
        "service_startup",
        "approvals",
        "javascript",
        "desktop",
        "workspace_runtime",
        "execution",
        "service_runtime",
    ]

    timeline_before_retry = timeline.copy()
    with pytest.raises(OSError, match="desktop cleanup failed"):
        await resources.close()
    await resources.close()
    await resources.close()
    assert timeline == [*timeline_before_retry, "service_startup", "desktop", "desktop"]


@pytest.mark.anyio
async def test_cancelled_resource_close_finishes_later_steps_before_propagating() -> None:
    started = asyncio.Event()

    async def stop_desktop():
        started.set()
        await asyncio.Future()

    desktop = AsyncMock(side_effect=stop_desktop)
    execution = AsyncMock()
    service = AsyncMock()
    resources = ProcessResourceOwner(
        close_subscription=AsyncMock(),
        cancel_service_startup=AsyncMock(),
        close_approvals=AsyncMock(),
        close_javascript=AsyncMock(),
        close_desktop=desktop,
        close_workspace=AsyncMock(),
        close_execution=execution,
        close_service=service,
        observe_failure=Mock(),
    )
    closing = asyncio.create_task(resources.close())
    await started.wait()
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    execution.assert_awaited_once()
    service.assert_awaited_once()
    desktop.side_effect = None
    await asyncio.gather(resources.close(), resources.close())
    assert desktop.await_count == 2
    execution.assert_awaited_once()
    service.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("turn_count", [0, 2])
async def test_root_session_end_uses_current_snapshot(
    turn_count: int,
) -> None:
    session, resources = _root_session(ConversationState(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
        turn_count=turn_count,
    ))
    session._lifecycle_id = 4
    session.remember_assistant_reply("  final answer\r\n")

    ended = await session.end(reason="exit")

    assert ended is None
    snapshot = session.assistant_reply_snapshot()
    assert snapshot is not None
    assert snapshot.source == "  final answer\r\n"
    assert [
        item.args[0]
        for item in resources.javascript_cleanup.await_args_list
    ] == ["sid_test_1_abcdef"]
    assert [
        item.args[0]
        for item in resources.desktop_cleanup.await_args_list
    ] == ["sid_test_1_abcdef"]

    resources.transcript.open.assert_called_once_with()
    resources.transcript.append.assert_called_once_with(
        "session.ended",
        actor="system",
        payload={"reason": "exit"},
    )
    resources.transcript.close.assert_called_once_with()
    resources.event_close.assert_awaited_once_with(
        "cid_test_12345678",
        "sid_test_1_abcdef",
    )


@pytest.mark.anyio
async def test_root_session_archive_migrates_then_ends_current_session() -> None:
    session, resources = _root_session(ConversationState(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
        turn_count=1,
    ))
    events = []
    resources.event_close.side_effect = lambda *_args, **_kwargs: events.append("end")
    resources.store.archive_session.side_effect = lambda **_kwargs: (
        events.append("archive")
        or {
            "cid": "cid_test_12345678",
            "sid": "sid_test_1_abcdef",
            "status": "archived",
        }
    )

    result = await session.archive_current()

    assert result["status"] == "archived"
    assert events == ["archive", "end"]
    assert resources.event_close.await_count == 1
    assert resources.transcript.append.call_args.kwargs["payload"]["reason"] == "archive"
    resources.store.archive_session.assert_called_once_with(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
    )


@pytest.mark.anyio
async def test_root_session_archive_rolls_back_when_lifecycle_end_fails() -> None:
    session, resources = _root_session(ConversationState(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
        turn_count=1,
    ))
    resources.event_close.side_effect = RuntimeError("end failed")

    with pytest.raises(RuntimeError, match="end failed"):
        await session.archive_current()

    resources.store.archive_session.assert_called_once_with(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
    )
    resources.store.unarchive_session.assert_called_once_with(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
    )


@pytest.mark.anyio
async def test_root_session_archive_rejects_unstarted_session() -> None:
    session, resources = _root_session()
    session.snapshot()

    with pytest.raises(LookupError, match="session is not started"):
        await session.archive_current()

    resources.event_close.assert_not_awaited()
    resources.store.archive_session.assert_not_called()


@pytest.mark.anyio
async def test_root_session_archive_allows_resumed_without_local_turn() -> None:
    session, resources = _root_session(ConversationState(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
    ))
    resources.store.archive_session.return_value = {
        "cid": "cid_test_12345678",
        "sid": "sid_test_1_abcdef",
        "status": "archived",
    }

    result = await session.archive_current()

    assert result["status"] == "archived"
    resources.store.archive_session.assert_called_once_with(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
    )
    assert resources.event_close.await_count == 1
    assert resources.transcript.append.call_args.kwargs["payload"]["reason"] == "archive"


@pytest.mark.anyio
async def test_root_session_reuses_binding_for_same_session() -> None:
    conversation = ConversationState(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
        turn_count=2,
    )
    session, _resources = _root_session(conversation)
    session._lifecycle_id = 4
    session.remember_assistant_reply("final answer")
    session.end = AsyncMock()

    metadata = await session.bind(
        "cid_test_12345678",
        "sid_test_1_abcdef",
        source="mcp_server",
    )

    assert metadata == {
        "cid": "cid_test_12345678",
        "sid": "sid_test_1_abcdef",
    }
    assert session._state is conversation
    assert session.turn_count == 2
    assert session._lifecycle_id == 4
    session.end.assert_not_awaited()


@pytest.mark.anyio
async def test_root_session_marks_new_binding_as_forkable_history() -> None:
    session, _resources = _root_session()
    session.end = AsyncMock()

    metadata = await session.bind(
        "cid_test_12345678",
        "sid_test_1_abcdef",
        source="tui:resume",
    )

    assert metadata == {
        "cid": "cid_test_12345678",
        "sid": "sid_test_1_abcdef",
    }
    assert session.turn_count == 0
    assert session.session_bound is True
    assert session.fork_source_available is True


@pytest.mark.anyio
@pytest.mark.parametrize("remaining", [False, True])
async def test_root_session_recovery_settles_only_matching_turns(remaining: bool) -> None:
    coordinates = TurnCoordinates("cid_test_12345678", "sid_test_1_abcdef", "turn_1")
    entries = tuple(
        TranscriptEntry("2026-09-07T00:00:00Z", event, coordinates.sid, turn_id, "system")
        for turn_id in (("turn_1", "turn_2") if remaining else ("turn_1",))
        for event in ("turn.started", "turn.reconciliation_required")
    )
    session, _resources = _root_session(transcript_entries=entries)
    await session.bind(coordinates.cid, coordinates.sid)
    other = replace(coordinates, sid="sid_other")
    assert not session.confirm_recovery(ConfirmedTurn(other, "completed", "unrelated"))
    assert session.assistant_reply_snapshot() is None
    assert session.confirm_recovery(ConfirmedTurn(coordinates, "completed", "recovered"))
    reply = session.assistant_reply_snapshot()
    assert reply is not None and reply.source == "recovered"
    await session.end(reason="exit")
    snapshot = session.take_exit_snapshot()
    assert snapshot is not None and snapshot.execution_settled is not remaining


@pytest.mark.anyio
async def test_root_session_restores_latest_final_reply_snapshot() -> None:
    entries = (
        TranscriptEntry(
            timestamp="2026-09-07T00:00:00Z",
            event="message.created",
            session_id="sid_test_1_abcdef",
            turn_id="turn_1",
            actor="assistant",
            payload={"content": "analysis", "phase": "commentary"},
        ),
        TranscriptEntry(
            timestamp="2026-09-07T00:00:01Z",
            event="message.created",
            session_id="sid_test_1_abcdef",
            turn_id="turn_1",
            actor="assistant",
            payload={"content": "  final\r\n", "phase": "final_answer"},
        ),
    )
    session, _resources = _root_session(transcript_entries=entries)
    session.end = AsyncMock()

    await session.bind(
        "cid_test_12345678",
        "sid_test_1_abcdef",
        source="tui:resume",
    )

    snapshot = session.assistant_reply_snapshot()
    assert snapshot is not None
    assert snapshot.content == "final"
    assert snapshot.source == "  final\r\n"
