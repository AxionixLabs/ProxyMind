# -*- coding: utf-8 -*-

import asyncio
from types import SimpleNamespace
from dataclasses import (
    asdict,
    replace,
)
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from composition import ApplicationHost
from agent.domain.transcripts import TranscriptEntry
from agent.application.turns.compact_result import CompactEvent
from agent.ports.compaction import CompactionRecoveryError
from agent.harness.process_resources import ProcessResourceOwner
from agent.harness.sessions.conversation import ConversationState
from agent.harness.sessions.root import RootConversationSession
from agent.domain.policies import preset_permissions
from agent.ports import TurnSessionContextPort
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
        discard_context_usage_prefix=Mock(),
        rename_session=Mock(return_value={"title": "Review current changes"}),
        archive_session=Mock(return_value={"status": "archived"}),
        unarchive_session=Mock(return_value={"status": "active"}),
    )
    lifecycle = SimpleNamespace(end=AsyncMock(return_value=True))
    shutdown_root = AsyncMock(return_value=(SimpleNamespace(
        thread=SimpleNamespace(sid="sid_child"),
    ),))
    hook_cleanup = AsyncMock()
    javascript_cleanup = AsyncMock()
    desktop_cleanup = AsyncMock()
    command_cleanup = Mock()
    event_close = AsyncMock()
    context_recovery = SimpleNamespace(load=AsyncMock(return_value=None))
    compaction_recovery = SimpleNamespace(load=AsyncMock(return_value=()))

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
        context_usage_recovery=context_recovery,
        compaction_recovery=compaction_recovery,
        workspace=lambda: "D:/workspace",
        permissions=lambda: preset_permissions("auto"),
        preference_config=lambda: {"primary": {"model": "test-model"}},
        fresh_preferences=fresh_preferences,
        permission_grants=None,
        approval_ledger=None,
        output_record_path="D:/logs/output.log",
        transcript_factory=Mock(return_value=transcript),
        transcript_path_for=lambda _sid: "D:/sessions/session.jsonl",
        hook_scope_provider=SimpleNamespace(),
        session_lifecycle=lifecycle,
        subagent_shutdown=shutdown_root,
        hook_session_cleanup=hook_cleanup,
        javascript_session_cleanup=javascript_cleanup,
        desktop_session_cleanup=desktop_cleanup,
        command_hook_cleanup=command_cleanup,
        event_session_close=event_close,
        await_cleanup=await_cleanup,
    )
    if state is not None:
        session._state = state
    return session, SimpleNamespace(
        transcript=transcript,
        store=store,
        lifecycle=lifecycle,
        shutdown_root=shutdown_root,
        hook_cleanup=hook_cleanup,
        javascript_cleanup=javascript_cleanup,
        desktop_cleanup=desktop_cleanup,
        command_cleanup=command_cleanup,
        event_close=event_close,
        context_recovery=context_recovery,
        compaction_recovery=compaction_recovery,
    )


@pytest.mark.anyio
@pytest.mark.parametrize("status", ("completed", "failed"))
async def test_resume_recovers_only_observed_manual_compaction_once(status) -> None:
    started = CompactEvent(status="started", cid="cid_test_12345678", sid="sid_test_1_abcdef", item_id="compact_1", event_seq=4)
    entry = TranscriptEntry("2026-09-14T00:00:00Z", "context.compaction.started", "sid_test_1_abcdef", None, "system", asdict(started))
    session, resources = _root_session(transcript_entries=(entry,))
    terminal = replace(started, status=status, event_seq=9, latency_ms=86420 if status == "completed" else None)
    resources.compaction_recovery.load.return_value = (
        replace(terminal, item_id="other"), replace(terminal, sid="other"), terminal, terminal,
    )
    await session.bind("cid_test_12345678", "sid_test_1_abcdef")
    resources.compaction_recovery.load.assert_awaited_once_with("cid_test_12345678", "sid_test_1_abcdef", after_seq=4)
    resources.transcript.append.assert_called_once()
    event_name = "context.compacted" if status == "completed" else "context.compaction.failed"
    assert resources.transcript.append.call_args.args[0] == event_name
    assert resources.transcript.append.call_args.kwargs["payload"]["latency_ms"] == terminal.latency_ms
    recovered = replace(entry, event=event_name, payload=asdict(terminal))
    session._history.read_transcript = Mock(return_value=(entry, recovered))
    await session.bind("cid_test_12345678", "sid_test_1_abcdef")
    assert resources.compaction_recovery.load.await_count == 1
    assert not session._pending_compactions


@pytest.mark.anyio
async def test_resume_paints_compaction_recovered_during_session_binding(tmp_path) -> None:
    started = CompactEvent(status="started", cid="cid_test_12345678", sid="sid_test_1_abcdef", item_id="compact_1", event_seq=4)
    entry = TranscriptEntry("2026-09-14T00:00:00Z", "context.compaction.started", started.sid, None, "system", asdict(started))
    entries = [entry]
    session, resources = _root_session(transcript_entries=(entry,))
    session._history.read_transcript = Mock(side_effect=lambda _sid: tuple(entries))
    terminal = replace(started, status="completed", event_seq=9, latency_ms=86420)
    resources.compaction_recovery.load.return_value = (terminal,)
    resources.transcript.append.side_effect = lambda event, **kwargs: entries.append(replace(entry, event=event, payload=kwargs["payload"]))
    runtime = TuiRuntime()
    host = SimpleNamespace(
        conversation=session, frontend=SimpleNamespace(runtime=runtime), history_workspace=str(tmp_path),
        settings=SimpleNamespace(config=ConfigSession(ConfigStore(tmp_path / "config.toml"), workspace=tmp_path, directory_override=True)),
    )
    with patch("frontends.tui.features.resume.preload_tui_prompt_context", AsyncMock()):
        assert await resume_history_session(host, {"cid": started.cid, "sid": started.sid, "workspace": str(tmp_path)})
    assert [cell.raw_text for cell in runtime.document.blocks] == ["• Context compacted  · 1m26s"]
    assert runtime.screen.activity_block is None


@pytest.mark.anyio
@pytest.mark.parametrize("failed", (False, True))
async def test_compaction_recovery_keeps_unknown_without_remote_terminal(failed) -> None:
    session, resources = _root_session(ConversationState(cid="cid_test_12345678", sid="sid_test_1_abcdef", fork_source_available=True))
    session.record_compaction(CompactEvent(status="started", cid="cid_test_12345678", sid="sid_test_1_abcdef", item_id="compact_1", event_seq=4))
    if failed:
        resources.compaction_recovery.load.side_effect = CompactionRecoveryError("unavailable")
    await session.bind("cid_test_12345678", "sid_test_1_abcdef")
    assert session._pending_compactions == {"compact_1": 4}
    resources.transcript.append.assert_not_called()


@pytest.mark.anyio
async def test_session_end_cancels_pending_compaction_recovery() -> None:
    session, resources = _root_session(ConversationState(cid="cid_test_12345678", sid="sid_test_1_abcdef", fork_source_available=True))
    session.record_compaction(CompactEvent(status="started", cid="cid_test_12345678", sid="sid_test_1_abcdef", item_id="compact_1", event_seq=4))
    entered, closed = asyncio.Event(), asyncio.Event()

    async def pending(*_args, **_kwargs):
        entered.set()
        try:
            await asyncio.Future()
        finally:
            closed.set()

    resources.compaction_recovery.load.side_effect = pending
    recovery = asyncio.create_task(session.bind("cid_test_12345678", "sid_test_1_abcdef"))
    await entered.wait()
    await session.end(reason="exit")
    with pytest.raises(asyncio.CancelledError):
        await recovery
    assert closed.is_set()
    assert session._compaction_recovery_task is None
    assert not session._pending_compactions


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
    resources.context_recovery.load.return_value = record
    await session.bind(record.cid, record.sid)
    assert session.context_usage.view.record == record
    assert [view.status for view in views][-2:] == ["pending", "known"]
    resources.store.save_context_usage.reset_mock()
    session.context_usage_recovery(record.cid, record.sid, pending=True)
    session.discard_context_usage_prefix(record.cid, record.sid, record.event_seq)
    resources.store.discard_context_usage_prefix.assert_called_once_with(
        record.cid, record.sid, record.event_seq,
    )
    session.record_context_usage(record)
    session.context_usage_recovery(record.cid, record.sid, pending=False)
    assert session.context_usage.view.status == "unknown"
    resources.store.save_context_usage.assert_not_called()
    resources.store.load_context_usage.return_value = None
    resources.context_recovery.load.return_value = None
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
    controller.command_hook_sessions = SimpleNamespace(clear=Mock())
    controller.execution = SimpleNamespace(rebuild_client_registry=Mock())

    workspace = ApplicationHost.set_history_workspace(
        controller,
        tmp_path / "current",
    )

    normalized = controller.workspace_runtime.replace.call_args.args[0]
    assert workspace == normalized
    assert controller.history_workspace == normalized
    controller.command_hook_sessions.clear.assert_called_once_with()
    controller.execution.rebuild_client_registry.assert_called_once_with()


def test_application_host_exposes_turn_session_context_port() -> None:
    controller = ApplicationHost.__new__(ApplicationHost)
    controller.activity = SimpleNamespace(enabled=False)
    controller.history_workspace = "D:/workspace"
    controller.hook_startup_warnings = ()
    controller.command_hook_sessions = SimpleNamespace()

    assert isinstance(controller, TurnSessionContextPort)
    assert controller.animate is False


@pytest.mark.anyio
async def test_resume_commits_workspace_after_old_hook_and_before_history_touch():
    session, resources = _root_session(ConversationState(
        cid="cid_test_12345678", sid="sid_test_1_abcdef",
    ))
    workspace = ["D:/previous"]
    session._workspace = lambda: workspace[0]
    timeline = []

    async def end_hook(*args, **kwargs):
        timeline.append(("hook", args[1].cwd))

    def commit():
        workspace[0] = "D:/target"
        timeline.append(("commit", workspace[0]))

    resources.lifecycle.end.side_effect = end_hook
    resources.store.touch_session.side_effect = lambda **kw: timeline.append(("touch", kw["workspace"]))
    await session.resume(
        {"cid": "cid_next_12345678", "sid": "sid_next_1_abcdef"},
        workspace_change=SimpleNamespace(commit=commit),
    )
    assert timeline == [("hook", "D:/previous"), ("commit", "D:/target"), ("touch", "D:/target")]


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
    resources.lifecycle.end.assert_not_awaited()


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
    host.history_workspace = normalize_workspace(launch)
    host.settings = SettingsSession(config, Preferences(config), preset_permissions("auto"))
    host.subagents = SimpleNamespace(bind_workspace=Mock())
    host.command_hook_sessions = SimpleNamespace(clear=Mock())
    host.javascript_execution = SimpleNamespace()
    host.desktop_execution = SimpleNamespace()
    host.approval_coordinator = SimpleNamespace()
    host.permission_grants = SimpleNamespace()
    host.runtime_services = SimpleNamespace(
        create_client_tool_registry=Mock(side_effect=ValueError("bad registry") if fail_preparation else None),
        create_builtin_tool_registry=Mock(),
    )
    host.execution = SimpleNamespace(
        activate_registries=Mock(), external_mcp=McpRuntimeOwner(runtime_factory=Mock()),
    )
    codings = []

    def create_coding(**kwargs):
        coding = SimpleNamespace(
            root=kwargs["root"], user_shell=SimpleNamespace(), close=AsyncMock(),
            preview_patch=Mock(), running_exec_sessions=AsyncMock(return_value={"items": []}),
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
            assert config.workspace == launch
            assert conversation.sid == "sid_test_1_abcdef"
            root_resources.lifecycle.end.assert_not_awaited()
            host.subagents.bind_workspace.assert_not_called()
            runtime.replace_transcript.assert_not_called()
            codings[1].close.assert_awaited_once()
            codings[0].close.assert_not_awaited()
        else:
            assert await resume_history_session(host, record)
            assert host.history_workspace == normalize_workspace(target)
            assert config.workspace == target
            assert config.launch_directory == launch
            assert host.settings.permissions.approval_policy == "never"
            assert host.features.subagents
            assert host.workspace_runtime.coding is codings[1]
            binding = host.subagents.bind_workspace.call_args.kwargs
            assert binding["execution_policy"] is host.workspace_runtime.execution_policy
            assert binding["patch_preview"] is codings[1].preview_patch
            assert binding["settings"].max_depth == 3
            assert binding["enabled"]
            host.execution.activate_registries.assert_called_once()
            assert root_resources.lifecycle.end.call_args.args[1].cwd == normalize_workspace(launch)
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
    controller.command_hook_sessions = SimpleNamespace(clear=Mock())
    controller.execution = SimpleNamespace(rebuild_client_registry=Mock())

    with pytest.raises(RuntimeError, match="replace failed"):
        ApplicationHost.set_history_workspace(controller, tmp_path / "current")

    assert controller.history_workspace == previous
    controller.command_hook_sessions.clear.assert_not_called()
    controller.execution.rebuild_client_registry.assert_not_called()


@pytest.mark.anyio
async def test_controller_stops_subagents_before_shared_resources() -> None:
    timeline = []
    async def step(name):
        timeline.append(name)

    resources = ProcessResourceOwner(
        close_subscription=lambda: step("subscription"),
        cancel_service_startup=lambda: step("service_startup"),
        shutdown_subagents=lambda: step("subagents"),
        close_approvals=lambda: step("approvals"),
        clear_command_hooks=lambda: timeline.append("command_hooks"),
        close_hooks=lambda: step("hooks"),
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
        "subagents",
        "approvals",
        "command_hooks",
        "hooks",
        "javascript",
        "desktop",
        "workspace_runtime",
        "execution",
        "service_runtime",
    ]


@pytest.mark.anyio
async def test_process_resources_resume_at_failed_step() -> None:
    timeline = []
    startup_attempts = []
    observe_failure = Mock()

    async def step(name):
        timeline.append(name)

    async def cancel_startup():
        startup_attempts.append(None)
        timeline.append("service_startup")
        if len(startup_attempts) == 1:
            raise RuntimeError("startup cleanup failed")

    resources = ProcessResourceOwner(
        close_subscription=lambda: step("subscription"),
        cancel_service_startup=cancel_startup,
        shutdown_subagents=lambda: step("subagents"),
        close_approvals=lambda: step("approvals"),
        clear_command_hooks=lambda: timeline.append("command_hooks"),
        close_hooks=lambda: step("hooks"),
        close_javascript=lambda: step("javascript"),
        close_desktop=lambda: step("desktop"),
        close_workspace=lambda: step("workspace_runtime"),
        close_execution=lambda: step("execution"),
        close_service=lambda: step("service_runtime"),
        observe_failure=observe_failure,
    )

    with pytest.raises(RuntimeError, match="startup cleanup failed"):
        await resources.close()
    failure = observe_failure.call_args.args[1]
    assert observe_failure.call_args.args[0] == "service_startup"
    assert isinstance(failure, RuntimeError)
    await resources.close()
    await resources.close()

    assert timeline == [
        "subscription",
        "service_startup",
        "service_startup",
        "subagents",
        "approvals",
        "command_hooks",
        "hooks",
        "javascript",
        "desktop",
        "workspace_runtime",
        "execution",
        "service_runtime",
    ]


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
    call = resources.lifecycle.end.await_args
    assert call.args[0] == 4
    context = call.args[1]
    assert context.session_id == "sid_test_1_abcdef"
    assert context.root_session_id == "sid_test_1_abcdef"
    assert context.conversation_id == "cid_test_12345678"
    assert context.model == "test-model"
    assert call.kwargs["reason"] == "exit"
    assert call.kwargs["transcript_path"] == "D:/sessions/session.jsonl"
    assert call.kwargs["last_assistant_message"] == "final answer"
    snapshot = session.assistant_reply_snapshot()
    assert snapshot is not None
    assert snapshot.source == "  final answer\r\n"
    resources.shutdown_root.assert_awaited_once_with(
        "sid_test_1_abcdef"
    )
    resources.hook_cleanup.assert_awaited_once_with("sid_child")
    assert [
        item.args[0]
        for item in resources.javascript_cleanup.await_args_list
    ] == ["sid_child", "sid_test_1_abcdef"]
    assert [
        item.args[0]
        for item in resources.desktop_cleanup.await_args_list
    ] == ["sid_child", "sid_test_1_abcdef"]
    resources.command_cleanup.assert_called_once_with(
        "sid_test_1_abcdef"
    )

    call.kwargs["before_dispatch"]()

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
    resources.lifecycle.end = AsyncMock(
        side_effect=lambda *_args, **_kwargs: events.append("end")
    )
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
    assert resources.lifecycle.end.await_count == 1
    assert resources.lifecycle.end.call_args.kwargs["reason"] == "archive"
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
    resources.lifecycle.end = AsyncMock(
        side_effect=RuntimeError("end failed")
    )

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
    resources.lifecycle.end = AsyncMock()

    with pytest.raises(LookupError, match="session is not started"):
        await session.archive_current()

    resources.lifecycle.end.assert_not_awaited()
    resources.store.archive_session.assert_not_called()


@pytest.mark.anyio
async def test_root_session_archive_allows_resumed_without_local_turn() -> None:
    session, resources = _root_session(ConversationState(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
    ))
    resources.lifecycle.end = AsyncMock()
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
    assert resources.lifecycle.end.await_count == 1
    assert resources.lifecycle.end.call_args.kwargs["reason"] == "archive"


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
