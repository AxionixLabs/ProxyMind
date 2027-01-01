# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import tomllib
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest
from mcp import (
    ClientSession,
    StdioServerParameters,
)
from mcp.client.stdio import stdio_client

from agent.adapters.protocol.native import (
    NativeKernel,
    NativeOutput,
)
from agent.adapters.protocol.native_agents import NativeAgents
from agent.adapters.protocol.native_callbacks import (
    HostCallbacks,
)
from agent.adapters.protocol.native_compaction import NativeCompaction
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_sessions import (
    NativeConnection,
    NativeSessions,
    ThreadBinding,
    connect_thread,
)
from agent.adapters.protocol.native_tasks import NativeTasks
from agent.adapters.protocol.turn_setup import review_target
from agent.application.turns.run_result import RunResult
from agent.application.views import NativeToolResultView
from agent.domain.mcp_elicitation import ElicitationResponse
from agent.domain.policies import PermissionSettings
from agent.domain.transcripts import TranscriptEntry
from agent.ports.process_tools import KernelTerminal
from agent.ports.session_deletion import (
    ThreadDeletionError,
    ThreadDeletionRequest,
    ThreadDeletionTarget,
)
from agent.protocol import ReviewIntent
from agent.protocol.commands import (
    GoalRun,
    SteerTurnInput,
    SubmitTurnCommand,
)
from infrastructure.config.paths import STATE_HOME_ENV
from infrastructure.sidecars import sky
from infrastructure.update.sky_manifest import (
    ENTRY,
    NODE,
    verify_sky_manifest,
)
from infrastructure.update.zyra import native_target
from metadata import const
from protocol.eidos import client as native_api
from protocol.schema import eidos as api


@pytest.mark.parametrize(("target", "wire"), [
    ({"type": "uncommitted_changes"}, {"type": "uncommittedChanges"}),
    (
        {"type": "base_branch", "branch": "main", "merge_base_sha": "a" * 40},
        {"type": "baseBranch", "branch": "a" * 40},
    ),
    ({"type": "commit", "sha": "b" * 40}, {"type": "commit", "sha": "b" * 40, "title": None}),
    ({"type": "custom", "instructions": "  Check changes  "}, {"type": "custom", "instructions": "Check changes"}),
])
def test_review_targets_follow_kernel_contract(target, wire):
    payload = review_target(ReviewIntent("cid", "sid", "turn", target, "existing"))
    assert payload == wire
    api.ReviewTarget.model_validate(payload)


@pytest.mark.anyio
@pytest.mark.parametrize(("phases", "expected"), [
    (("commentary", "partial_answer", "final_answer"), "2"),
    (("commentary", "partial_answer"), ""),
    ((None, None), "1"),
    (("final_answer", None), "0"),
])
async def test_final_reply_preserves_display_phases_without_joining_progress(phases, expected):
    from agent.adapters.protocol.native_history import final_reply_item

    turn = api.Turn.model_validate({
        "id": "t", "status": "completed", "items": [
            {"id": str(i), "type": "agentMessage", "text": str(i), "phase": phase}
            for i, phase in enumerate(phases)
        ],
    })
    transcript = Mock()
    sink = NativeOutput(SimpleNamespace(content=AsyncMock()), transcript, Mock(), {}, {}, AsyncMock(), set())
    assert (await sink.finish(turn)).assistant_text == expected
    assert final_reply_item(turn) == ((expected, expected) if expected else None)
    assert tuple(call.kwargs["payload"].get("phase") for call in transcript.append.call_args_list) == phases
    for callback in (sink.activity.assistant_buffered, sink.activity.assistant_settled):
        assert tuple(call.kwargs["phase"] for call in callback.await_args_list) == phases


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["spawn_agent", "list_agents", "followup_task", "send_message"])
async def test_child_control_requires_current_parent_and_live_turn(tmp_path, name):
    history = Mock()
    data = {"agents": {
        "child": {"path": "/root/check", "status": "running"},
        "nested": {"path": "/root/check/deep", "status": "running"},
    }}
    history.read_transcript.return_value = [
        TranscriptEntry("t", "tool.completed", "sid", "id", "tool", {"name": name, "result": {"data": payload}})
        for name, payload in ((name, data), ("extension", {"agents": {"fake": {"status": "running"}}}))
    ]
    sessions = NativeSessions(NativeRuntime(Path(sys.executable), tmp_path), history, str, Mock(), Mock())
    agents = NativeAgents(sessions)
    assert (await agents.get("sid", "child")).status == "unknown"
    client = AsyncMock()
    sessions.active_threads["sid"] = ("root", client)
    child, nested = await agents.snapshots("sid")
    assert child.interruptible and not nested.interruptible and nested.parent_agent_id == "child"
    turn = SimpleNamespace(id="active", status=SimpleNamespace(value="inProgress"))
    thread = SimpleNamespace(id="child", parent_thread_id="other", turns=[turn])
    client.thread_read.return_value = SimpleNamespace(thread=thread)
    client.request.return_value = SimpleNamespace(data=[turn], next_cursor=None)
    with pytest.raises(ValueError, match="不属于"):
        await agents.interrupt("sid", "child")
    thread.parent_thread_id = "root"
    await agents.interrupt("sid", "child")
    turn.status.value = "completed"
    with pytest.raises(ValueError, match="未执行"):
        await agents.interrupt("sid", "child")
    sessions.active_threads.clear()
    with pytest.raises(ValueError, match="没有"):
        await agents.interrupt("sid", "child")
    client.turn_interrupt.assert_awaited_once_with("child", "active")


@pytest.mark.anyio
@pytest.mark.parametrize("state", ["inProgress", "completed", "missing"])
async def test_server_stream_restores_only_original_turn_without_replaying(tmp_path, state):
    from protocol.eidos.errors import TransportClosedError
    from protocol.schema.eidos import Turn

    runtime = NativeRuntime(None, tmp_path).cloud("https://example.invalid", AsyncMock())
    sessions = NativeSessions(runtime, Mock(), lambda: str(tmp_path), Mock(), Mock())
    kernel = NativeKernel(runtime, Mock(), sessions=sessions)
    ctx = SimpleNamespace(cid="c", sid="s", turn_id="t", session_state=Mock())
    execution = SimpleNamespace(context=ctx, message="start", input_payload={}, goal=None)
    client, fresh = AsyncMock(), AsyncMock()
    client.unregister_turn_notifications = Mock()
    fresh.unregister_turn_notifications = Mock()
    client.receipts = fresh.receipts = Mock()
    client.submit_once.return_value = native_api.TurnSubmission("original", True)
    events = []
    sink = Mock(input_event=events.append, project_progress=AsyncMock())
    sink.connection = SimpleNamespace(
        client=fresh, config=await runtime.configure("", {}, None), reconnect=AsyncMock(),
    )
    sink.stream = AsyncMock(side_effect=[TransportClosedError("test"), RunResult(status="completed")])
    sink.finish = AsyncMock(return_value=RunResult(status="reconciliation_required" if state == "missing" else "completed"))
    turn = None if state == "missing" else Turn(id="original", status=state, items=[])
    with patch("agent.adapters.protocol.native.recorded_turn", AsyncMock(return_value=turn)):
        result = await kernel._submit(client, "thread", execution, sink)
    client.submit_once.assert_awaited_once()
    fresh.submit_once.assert_not_awaited()
    sink.connection.reconnect.assert_awaited_once_with(runtime, "thread", "original")
    assert [event.type for event in events] == ["turn.started"]
    assert result.ok == (state != "missing")
    if state == "inProgress":
        assert sink.stream.await_args.args == (fresh, "original")
    else:
        sink.stream.assert_awaited_once()
        sink.finish.assert_awaited_once_with(turn)
    assert not sessions.active_threads


@pytest.mark.anyio
@pytest.mark.parametrize(("cancel", "confirmed"), [(False, True), (True, True), (True, False)])
async def test_local_input_registered_after_acceptance_and_released_on_exit(tmp_path, cancel, confirmed):
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    sessions = NativeSessions(runtime, Mock(), lambda: str(tmp_path), Mock(), Mock())
    kernel = NativeKernel(runtime, Mock(), sessions=sessions)
    ctx = SimpleNamespace(cid="c", sid="s", turn_id="t", session_state=Mock())
    execution = SimpleNamespace(context=ctx, message="start", input_payload={}, goal=None)
    client = AsyncMock()
    client.receipts = Mock()
    client.receipts.turn.return_value = None
    client.unregister_turn_notifications = Mock()
    client.submit_once.return_value = native_api.TurnSubmission("native-turn", True)
    client.request.return_value = api.TurnSteerResponse(turn_id="native-turn")
    sink = Mock()
    events = []
    sink.input_event = events.append
    sink.finish = AsyncMock(return_value=RunResult(status="interrupted" if confirmed else "reconciliation_required"))
    value = SteerTurnInput(client_message_id="message", text="more")

    async def stream(_client, turn_id):
        assert turn_id == "native-turn"
        assert [e.type for e in events] == ["turn.started"]
        assert not await sessions.steer("c", "s", "other", value)
        assert not await sessions.steer("c", "s", "t", SteerTurnInput(
            client_message_id="selection", text="inspect", extras={"selection": {"x": 1}},
        ))
        for _ in range(2):
            assert await sessions.steer("c", "s", "t", value)
        assert await sessions.steer("c", "s", "t", SteerTurnInput("message", "changed")) is None
        assert [e.type for e in events] == ["turn.started"]
        sink.transcript.append.assert_not_called()
        echo = api.ThreadItem.model_validate({
            "type": "userMessage", "id": "user-2", "clientId": "message",
            "content": [{"type": "text", "text": "more"}],
        })
        sink.active_input.observe(echo)
        sink.active_input.observe(echo)
        assert [e.type for e in events] == ["turn.started", "turn.input.accepted"]
        assert events[-1].client_message_id == "message"
        if cancel:
            raise asyncio.CancelledError
        return RunResult(status="completed")

    sink.stream = stream
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await kernel._submit(client, "thread", execution, sink)
        client.turn_interrupt.assert_awaited_once_with("thread", "native-turn")
    else:
        assert (await kernel._submit(client, "thread", execution, sink)).ok
        client.turn_interrupt.assert_not_awaited()
    client.submit_once.assert_awaited_once()
    assert [call.kwargs["terminal"] for call in ctx.session_state.observe_kernel_turn.call_args_list] == ([False, True] if confirmed else [False])
    client.request.assert_awaited_once_with("turn/steer", {
        "threadId": "thread", "expectedTurnId": "native-turn", "clientUserMessageId": "message",
        "input": [{"type": "text", "text": "more"}],
    }, response_model=api.TurnSteerResponse)
    client.unregister_turn_notifications.assert_called_once_with("native-turn")
    sink.transcript.append.assert_called_once()
    assert not sessions.controls and not sessions.active_threads


@pytest.mark.anyio
async def test_fork_unknown_result_is_never_resubmitted(tmp_path):
    history, writer = Mock(), Mock()
    history.read_transcript.return_value = ()
    sessions = NativeSessions(NativeRuntime(tmp_path / "runtime", tmp_path), history, str, writer, str)
    ThreadBinding(tmp_path, "", "c", "s").resolve("thread")
    args = dict(cid="c", sid="s", request_id="fork", prompt_source="none")
    client = AsyncMock()
    client.initialize.side_effect = [TimeoutError("before submission"), None]
    client.thread_fork.side_effect = TimeoutError("after submission")
    with patch.object(NativeRuntime, "configure"), patch.object(native_api, "EidosClient") as create:
        create.return_value.__aenter__.return_value = client
        with pytest.raises(TimeoutError, match="before submission"):
            await sessions.fork_session(**args)
        client.thread_fork.assert_not_awaited()
        with pytest.raises(TimeoutError, match="after submission"):
            await sessions.fork_session(**args)
        with pytest.raises(RuntimeError, match="阻止重复创建"):
            await sessions.fork_session(**args)
        client.thread_fork.assert_awaited_once()
        assert client.thread_fork.await_args.args[1]["excludeTurns"] is True
    writer.assert_not_called()


@pytest.mark.anyio
async def test_fork_replays_edits_once_and_restores_selected_input(tmp_path):
    history, writer = Mock(), Mock()
    history.read_transcript.return_value = (
        TranscriptEntry("t", "message.created", "s", "rejected", "user", {"content": "declined"}),
        TranscriptEntry("t", "turn.failed", "s", "rejected", "system", {"input_rejected": True}),
        TranscriptEntry("t", "turn.started", "s", "unsent", "system", {"client_message_id": "unsent"}),
        TranscriptEntry("t", "message.created", "s", "unsent", "user", {"content": "uncertain"}),
        TranscriptEntry("t", "message.created", "s", "1", "user", {"content": "before"}),
        TranscriptEntry("t", "message.updated", "s", "1", "user", {"content": "edited"}),
        TranscriptEntry("t", "message.created", "s", "1", "assistant", {"content": "reply"}),
        TranscriptEntry("t", "message.created", "s", "2", "user", {
            "content": "draft", "extras": {"selection": {"x": 1}}, "attachments": [{"filename": "note"}],
        }),
    )
    sessions = NativeSessions(NativeRuntime(tmp_path / "runtime", tmp_path), history, str, writer, str)
    args = dict(cid="c", sid="s", request_id="fork1", before_turn_id="2", prompt_source="server")
    receipt = await sessions.fork_session(**args)
    assert receipt == await sessions.fork_session(**args)
    assert receipt.copied_turns == 1 and receipt.copied_items == 2
    assert receipt.prompt.values() == {
        "message": "draft", "extras": {"selection": {"x": 1}}, "attachments": [{"filename": "note"}],
    }
    assert [call.kwargs["payload"]["content"] for call in writer.return_value.append.call_args_list] == [
        "edited", "reply",
    ]
    with pytest.raises(ValueError, match="不一致"):
        await sessions.fork_session(**{**args, "before_turn_id": "1"})
    with pytest.raises(ValueError, match="定位"):
        await sessions.fork_session(**{**args, "before_turn_id": "missing"})


@pytest.mark.anyio
async def test_deletion_recovery_never_resubmits_or_confirms_an_unreadable_index(tmp_path):
    sessions = NativeSessions(NativeRuntime(tmp_path / "missing", tmp_path), Mock(), str, Mock(), str)
    request = ThreadDeletionRequest("id", ThreadDeletionTarget("cid", "sid"))
    binding = ThreadBinding(tmp_path, "workspace", "cid", "sid")
    binding.resolve("thread")
    with pytest.raises(ThreadDeletionError, match="local_delete_pending"):
        await sessions.recover(request)
    assert binding.resolve() == "thread"
    (tmp_path / "threads.sqlite3").write_bytes(b"not a sqlite file")
    with pytest.raises(ThreadDeletionError, match="thread_lookup_failed"):
        await sessions.recover(request)


def test_native_thread_binding_never_replaces_or_crosses_workspaces(tmp_path):
    first = ThreadBinding(tmp_path, "workspace", "c", "s")
    assert first.resolve("first") == "first"
    with pytest.raises(sqlite3.IntegrityError):
        first.resolve("second")
    assert first.resolve() == "first"
    assert ThreadBinding(tmp_path, "other", "c", "s").resolve() is None


@pytest.mark.anyio
async def test_host_callbacks_preserve_user_choice():
    coordinator = AsyncMock()
    coordinator.request_outcome.return_value = SimpleNamespace(decision="decline")
    context = SimpleNamespace(
        approval_coordinator=coordinator, permissions=SimpleNamespace(approval_policy="on-request"),
        turn_id="t", sid="s", cwd="/work", agent=SimpleNamespace(agent_id="root"),
    )
    dialog = AsyncMock()
    dialog.request_elicitation.return_value = ElicitationResponse("accept", (("q", "yes"),))
    host = HostCallbacks(context, {}, dialog)
    method = "item/commandExecution/requestApproval"
    assert await host.answer(method, {
        "itemId": "i", "command": "ls", "availableDecisions": ["accept", "decline"],
    }) == {"decision": "decline"}
    assert await host.answer(method, {"itemId": "j", "command": "ls"}) == {"decision": "cancel"}
    assert await host.answer("item/tool/requestUserInput", {
        "itemId": "ask", "questions": [{"id": "q", "question": "Continue?"}],
    }) == {"answers": {"q": {"answers": ["user_note: yes"]}}}


@pytest.mark.anyio
async def test_model_profile_preserves_context_and_points_to_missing_settings(tmp_path):
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    primary = {"provider": "local-main", "enabled": False, "route": "chat_completions"}
    with native_api.ReceiptStore() as store:
        with pytest.raises(ValueError, match=r"\[model_providers.local-main\].*model.*base_url"):
            await runtime.configure(str(tmp_path), {"primary": primary}, store)
        primary["base_url"] = "http://127.0.0.1:1234/v1"
        with pytest.raises(ValueError, match=r"\[model_providers.local-main\].*model"):
            await runtime.configure(str(tmp_path), {"primary": primary}, store)
        primary.update(enabled=True, model="local.2", model_context_window=5000000,
                       model_auto_compact_token_limit=200000)
        config = await runtime.configure(str(tmp_path), {"primary": primary}, store)
        settings = tomllib.loads("\n".join(config.config_overrides))
        assert settings["model_providers"]["host"]["models"]["local.2"]["context_window"] == 5000000
        assert settings["model_auto_compact_token_limit"] == 200000
        assert "AGENT_MODEL_KEY" not in config.env


@pytest.mark.anyio
@pytest.mark.parametrize(("decision", "scope", "strict"), [
    ("grantForTurn", "turn", False),
    ("grantForSession", "session", False),
    ("grantForTurnWithStrictAutoReview", "turn", True),
])
async def test_native_permission_request_only_returns_displayed_entries(tmp_path, decision, scope, strict):
    coordinator = AsyncMock()
    coordinator.request_outcome.return_value = SimpleNamespace(decision=decision)
    context = SimpleNamespace(
        approval_coordinator=coordinator, permissions=SimpleNamespace(approval_policy="on-request"),
        sid="session", turn_id="turn", cwd=str(tmp_path),
    )
    host = HostCallbacks(context, {}, None)
    method = "item/permissions/requestApproval"
    entry = {"path": {"type": "path", "path": str(tmp_path)}, "access": "read"}
    params = {"itemId": "p", "permissions": {
        "fileSystem": {"entries": [entry], "write": [str(tmp_path.parent)]}, "network": {"enabled": True},
    }}
    assert await host.answer(method, params) == {
        "permissions": {"network": {"enabled": True}, "fileSystem": {"entries": [entry]}},
        "scope": scope, "strictAutoReview": strict,
    }
    assert coordinator.request_outcome.await_args.args[0]["permissions"] == {
        "network": {"enabled": True}, "file_system": {"entries": [{"access": "read", "path": str(tmp_path)}]},
    }
    denied = {"permissions": {}, "scope": "turn"}
    for invalid in ({"fileSystem": {"write": ["relative"]}}, {"network": {"enabled": True}, "unknown": True},
                    {"fileSystem": {"entries": [{"path": {"type": "special"}, "access": "write"}]}}):
        assert await host.answer(method, {**params, "permissions": invalid}) == denied
    context.permissions.approval_policy = "never"
    assert await host.answer(method, params) == denied
    coordinator.request_outcome.assert_awaited_once()
    context.permissions.approval_policy = "on-request"
    coordinator.request_outcome.return_value = SimpleNamespace(decision="decline")
    assert await host.answer(method, params) == denied


@pytest.mark.anyio
async def test_durable_preferences_resolve_credentials_only_for_the_selected_profile(tmp_path):
    primary = {
        "provider": "profile", "kind": "openai_compatible", "enabled": True,
        "apikey": "credential-sentinel", "route": "chat_completions", "model": "local",
        "base_url": "http://127.0.0.1:9876/v1",
    }
    preferences = {"primary": primary}
    command = SubmitTurnCommand.create(message="test", pref_config=preferences)
    assert "credential-sentinel" not in json.dumps(command.to_dict())
    runtime = NativeRuntime(Path(sys.executable), tmp_path, lambda: preferences)
    snapshot = command.pref_config_value()
    with native_api.ReceiptStore() as store:
        config = await runtime.configure(str(tmp_path), snapshot, store)
        assert config.env["AGENT_MODEL_KEY"] == "credential-sentinel"
        for field, changed in (("provider", "other"), ("base_url", "http://127.0.0.1:1234/v1")):
            other = {"primary": {**snapshot["primary"], field: changed}}
            config = await runtime.configure(str(tmp_path), other, store)
            assert "AGENT_MODEL_KEY" not in config.env


@pytest.mark.anyio
async def test_model_credentials_are_bound_to_explicit_endpoint(tmp_path):
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    with native_api.ReceiptStore() as store:
        primary = {"enabled": True, "apikey": "test-key", "route": "chat_completions", "model": "local"}
        with pytest.raises(ValueError, match="地址"):
            await runtime.configure(str(tmp_path), {"primary": primary}, store)
        primary["base_url"] = "https://:password@example.org/v1"
        with pytest.raises(ValueError, match="地址"):
            await runtime.configure(str(tmp_path), {"primary": primary}, store)
        primary["base_url"] = "http://127.0.0.1:8080/v1"
        config = await runtime.configure(str(tmp_path), {"primary": primary}, store)
        assert "test-key" not in str(config.config_overrides)
        assert config.env["AGENT_MODEL_KEY"] == "test-key"
        compact = await runtime.configure(str(tmp_path), {"primary": primary}, store, operation="compact")
        assert compact.config_overrides == config.config_overrides
        assert compact.env["AGENT_MODEL_KEY"] == "test-key"
        assert compact.tool_capabilities is None
        management = await runtime.configure(str(tmp_path), {"primary": primary}, store, operation="management")
        assert "AGENT_MODEL_KEY" not in management.env
        assert management.tool_capabilities is None
        shell = await runtime.configure(str(tmp_path), {"primary": primary}, store, operation="shell")
        assert "AGENT_MODEL_KEY" not in shell.env
        assert 'model_provider="host"' in shell.config_overrides
        assert not any("env_key" in field or "test-key" in field for field in shell.config_overrides)
        assert shell.required_capabilities == ("approvals",)
        assert shell.tool_capabilities["dynamicTools"] is False
        assert "AGENT_EXEC_SERVER_URL" not in config.env
        assert 'model_providers.host.wire_api="chat"' in config.config_overrides
        assert config.server_bin == str(runtime.binary)


@pytest.mark.anyio
@pytest.mark.parametrize("route", ["responses", "chat_completions", "messages"])
async def test_local_model_capabilities(tmp_path, route):
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    primary = {"enabled": True, "route": route, "model": "test.v1", "base_url": "http://localhost/v1"}
    with native_api.ReceiptStore() as store:
        for options in ({}, {"apply_patch": False, "image_input": True}, {"image_input": False}):
            config = await runtime.configure(str(tmp_path), {"primary": {**primary, **options}}, store)
            settings = tomllib.loads("\n".join(config.config_overrides))
            assert settings["model_providers"]["host"]["models"]["test.v1"] == {"apply_patch": True, **options}


@pytest.mark.anyio
@pytest.mark.parametrize("ok", [True, False])
async def test_sky_native_mcp_events_render_title_without_forwarding_images(ok):
    args = {"title": "检查费用", "code": "check()"}
    text = "54" if ok else "execution failed"
    expected = {"output" if ok else "error": text}
    output = SimpleNamespace(presentation=AsyncMock())
    transcript = Mock()
    sink = NativeOutput(output, transcript, Mock(), {}, {}, AsyncMock(), set())
    item = {"type": "mcpToolCall", "server": "cua_repl", "tool": "js", "arguments": args, "id": "call-js"}
    await sink.project_item(api.ThreadItem.model_validate({**item, "status": "inProgress"}), completed=False)
    assert sink.sky_used
    reply = {"result": {"content": [{"type": "text", "text": text}, {"type": "image", "data": "secret"}]}} if ok else {"error": {"message": text}}
    done = api.ThreadItem.model_validate({**item, **reply, "status": "completed" if ok else "failed"})
    await sink.project_item(done, completed=True)
    await sink.project_item(done, completed=True)
    start, finish = output.presentation.emit.await_args_list
    result = finish.args[0]
    assert isinstance(result, NativeToolResultView)
    assert result.call_id == start.args[0].call_id == item["id"]
    assert result.arguments == start.args[0].arguments == args
    assert result.data == expected and result.text == text and result.ok is ok
    recorded = transcript.append.call_args.kwargs["payload"]
    assert recorded["arguments"] == args
    assert recorded["result"] == {"ok": ok, "text": text, "data": expected, "attachments": []}


@pytest.mark.anyio
@pytest.mark.parametrize("permission", ["capture", "accessibility", "post", "listen", "unknown", {"bad": True}])
async def test_sky_forward_only_recognized_permission_codes_from_failed_tool(permission):
    output = SimpleNamespace(presentation=AsyncMock())
    sink = NativeOutput(output, Mock(), Mock(), {}, {}, AsyncMock(), set())
    item = api.ThreadItem.model_validate({
        "type": "mcpToolCall", "server": "cua_repl", "tool": "js", "arguments": {}, "id": "check",
        "status": "failed", "result": {
            "content": [{"type": "text", "text": "Grant access"}],
            "structuredContent": {"permissionRequired": permission, "private": "not for display"},
        },
    })
    await sink.project_item(item, completed=True)
    expected = {"error": "Grant access"}
    if permission in ("capture", "accessibility", "post", "listen"):
        expected["permission_required"] = permission
    assert output.presentation.emit.await_args.args[0].data == expected


@pytest.mark.anyio
@pytest.mark.parametrize("case", ["command", "declined", "dynamic", "files"])
async def test_native_tool_history_matches_frontend_and_deduplicates_events(tmp_path, case):
    payload = {
        "command": {
            "type": "commandExecution", "command": "exit 7", "commandActions": [], "cwd": str(tmp_path),
            "status": "failed", "aggregatedOutput": "failed command", "exitCode": 7,
        },
        "declined": {
            "type": "commandExecution", "command": "echo test", "commandActions": [], "cwd": str(tmp_path),
            "status": "declined",
        },
        "dynamic": {
            "type": "dynamicToolCall", "tool": "test_tool", "arguments": {"q": "query"},
            "status": "completed", "success": True, "contentItems": [{"type": "inputText", "text": "found"}],
        },
        "files": {
            "type": "fileChange", "status": "completed",
            "changes": [{"kind": {"type": "add"}, "path": "example.txt", "diff": "+hello"}],
        },
    }[case]
    item = api.ThreadItem.model_validate({**payload, "id": "call-1"})
    output = SimpleNamespace(presentation=AsyncMock())
    transcript = Mock()
    sink = NativeOutput(output, transcript, Mock(), {}, {}, AsyncMock(), set())
    for completed in (False, False, True, True):
        await sink.project_item(item, completed=completed)
    started, finished = transcript.append.call_args_list
    assert started.args == ("tool.started",)
    assert finished.args == ("tool.failed" if case in {"command", "declined"} else "tool.completed",)
    assert finished.kwargs["payload"]["result"]["text"] == {
        "command": "failed command", "declined": "", "dynamic": "found", "files": "example.txt\n+hello",
    }[case]
    start, result = output.presentation.emit.await_args_list
    assert start.args[0].call_id == result.args[0].call_id == "call-1"
    assert result.args[0].ok == (case not in {"command", "declined"})
    if case in {"command", "declined"}:
        assert result.args[0].status == finished.kwargs["payload"]["status"] == payload["status"]
        assert start.args[0].arguments["command"] == result.args[0].arguments["command"] == payload["command"]


@pytest.mark.anyio
async def test_kernel_hooks_only_project_current_turn_once_without_model_context():
    output = SimpleNamespace(presentation=AsyncMock())
    transcript, client = Mock(), AsyncMock()
    sink = NativeOutput(output, transcript, Mock(), {}, {}, AsyncMock(), set(), source_thread=("root", client))
    run = {
        "id": "h", "displayOrder": 1, "eventName": "preToolUse", "executionMode": "sync",
        "handlerType": "command", "scope": "turn", "startedAt": 1,
        "sourcePath": "/project/hooks.json", "status": "running", "entries": [],
    }
    start = api.HookStartedNotification.model_validate({"threadId": "root", "turnId": "turn", "run": run})
    end = api.HookCompletedNotification.model_validate({
        "threadId": "root", "turnId": "turn",
        "run": {**run, "status": "blocked", "durationMs": 20, "entries": [
            {"kind": "context", "text": "model only"}, {"kind": "warning", "text": "policy"},
        ]},
    })
    terminal = api.TurnCompletedNotification.model_validate({
        "threadId": "root", "turn": {"status": "completed", "id": "turn", "items": []},
    })
    events = (
        end.model_copy(update={"thread_id": "other"}), end.model_copy(update={"turn_id": "old"}),
        start, start, end, end, start, terminal,
    )
    client.next_turn_notification.side_effect = [SimpleNamespace(payload=event) for event in events]
    await sink.stream(client, "turn")
    first, last = [call.args[0] for call in output.presentation.emit.await_args_list]
    assert first.event == "PreToolUse" and first.phase == "started"
    assert first.id == last.id and last.phase == "completed"
    assert last.status == "blocked" and last.duration_ms == 20
    assert [entry.text for entry in last.entries] == ["policy"]
    transcript.append.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["completed", "failed", "interrupted"])
async def test_kernel_plan_and_collaboration_survive_duplicate_notifications_and_replay(status):
    output = SimpleNamespace(presentation=AsyncMock())
    transcript = Mock()
    activity = AsyncMock()
    sink = NativeOutput(output, transcript, Mock(), {}, {}, activity, set())
    update = api.TurnPlanUpdatedNotification.model_validate({
        "threadId": "root", "turnId": "turn", "plan": [{"step": "inspect", "status": "inProgress"}],
    })
    proposed = {"id": "p", "type": "plan", "text": "verify report"}
    collab = {
        "id": "child", "type": "collabAgentToolCall", "tool": "spawnAgent",
        "senderThreadId": "root", "receiverThreadIds": ["worker"], "prompt": "check",
        "agentsStates": {"worker": {"status": "running"}}, "status": status,
    }
    terminal = api.TurnCompletedNotification.model_validate({
        "threadId": "root", "turn": {"status": "completed", "id": "turn", "items": [proposed, collab]},
    })
    client = AsyncMock()
    client.next_turn_notification.side_effect = [
        SimpleNamespace(payload=event) for event in (update, update, terminal)
    ]
    for item in terminal.turn.items:
        await sink.project_item(item, completed=False)
    result = await sink.stream(client, "turn")
    await sink.finish(terminal.turn)
    assert result.assistant_text == ""
    assert [c.args[0] for c in transcript.append.call_args_list] == [
        "tool.started", "plan.updated", "plan.updated", "tool.completed" if status == "completed" else "tool.failed",
    ]
    start, steps, proposal, end = [c.args[0] for c in output.presentation.emit.await_args_list]
    assert steps.items[0].status == "in_progress"
    assert proposal.explanation == "verify report"
    assert start.call_id == end.call_id == "child"
    assert end.ok is (status == "completed")
    payload = transcript.append.call_args_list[-1].kwargs["payload"]
    assert payload["name"] == "spawn_agent"
    assert payload["result"]["data"]["agents"]["worker"]["status"] == "running"
    activity.tool_started.assert_awaited_once()
    activity.tool_completed_and_wait.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize(("kind", "status"), [
    ("started", "running"), ("completed", "completed"),
    ("interacted", "interacted"), ("interrupted", "interrupted"),
])
async def test_v2_activity_is_distinct_from_tool_completion_and_not_replayed_twice(kind, status):
    output = SimpleNamespace(presentation=AsyncMock(), context=SimpleNamespace(cid="c", sid="s", turn_id="t"))
    transcript = Mock()
    sink = NativeOutput(output, transcript, Mock(), {}, {}, AsyncMock(), set())
    item = api.ThreadItem.model_validate({
        "id": "activity", "type": "subAgentActivity", "agentThreadId": "child",
        "agentPath": "/root/verify", "kind": kind,
    })
    await sink.project_item(item, completed=False)
    turn = SimpleNamespace(items=[item], status=api.TurnStatus.completed, error=None, id="t")
    await sink.finish(turn)
    await sink.project_item(item, completed=True)
    assert [call.args[0] for call in transcript.append.call_args_list] == ["tool.started", "tool.completed"]
    assert output.presentation.emit.await_count == 2
    payload = transcript.append.call_args_list[-1].kwargs["payload"]
    assert payload["result"]["data"]["agents"]["child"] == {"path": "/root/verify", "status": status}


@pytest.mark.anyio
async def test_native_progress_is_bounded_scoped_and_never_an_assistant_reply():
    client = AsyncMock()
    output = SimpleNamespace(presentation=AsyncMock())
    sink = NativeOutput(output, Mock(), Mock(), {}, {}, AsyncMock(), set(), source_thread=("root", client))
    ids = dict(thread_id="root", turn_id="t", item_id="i")
    command = api.CommandExecutionOutputDeltaNotification(**ids, delta="x" * 900)
    events = [
        command.model_copy(update={"thread_id": "foreign", "item_id": "other"}),
        command.model_copy(update={"turn_id": "old", "item_id": "old"}),
        command, command,
        api.McpToolCallProgressNotification(**ids, message="50%"),
        api.PlanDeltaNotification(**ids, delta="step"),
        api.FileChangeOutputDeltaNotification(**ids, delta="patch"),
        api.TurnDiffUpdatedNotification(thread_id="root", turn_id="t", diff="diff"),
        api.TurnCompletedNotification(thread_id="root", turn=api.Turn(id="t", status="completed", items=[])),
    ]
    client.next_turn_notification.side_effect = [SimpleNamespace(payload=event) for event in events]
    result = await sink.stream(client, "t")
    assert not result.assistant_text
    assert [call.args[0].text for call in output.presentation.emit.await_args_list] == [
        "x" * 512, "50%", "step", "patch", "diff",
    ]
    sink.transcript.append.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("case", [
    "verified", "unrelated", "superseded", "unavailable", "same_second",
    "retry", "failed", "missing", "duplicate", "commentary", "partial_answer",
])
async def test_completed_child_reads_only_verified_reply_once(case):
    client = AsyncMock()
    transcript = Mock()
    sink = NativeOutput(SimpleNamespace(presentation=AsyncMock()), transcript, Mock(), {}, {}, AsyncMock(), set())
    sink.source_thread = ("root", client)
    activity = api.ThreadItem.model_validate({
        "id": "opaque-item", "type": "subAgentActivity", "agentThreadId": "child",
        "agentTurnId": None if case == "missing" else "t",
        "agentPath": "/root/verify", "kind": "completed", "completedAtMs": 5000,
    })
    turn = api.Turn.model_validate({
        "status": "failed" if case == "failed" else "completed",
        "id": "newer" if case == "superseded" else "t", "completedAt": 5,
        "items": [{
            "type": "agentMessage", "id": "m", "text": "child-only",
            "phase": case if case in {"commentary", "partial_answer"} else "final_answer",
        }],
    })
    client.thread_read.return_value.thread = SimpleNamespace(
        id="child", parent_thread_id="other" if case == "unrelated" else "root", turns=[turn],
    )
    if case == "duplicate":
        client.thread_read.return_value.thread.turns.append(turn)
    if case == "same_second":
        client.thread_read.return_value.thread.turns.append(api.Turn.model_validate({
            "id": "later", "status": "completed", "completedAt": 5,
            "items": [{"type": "agentMessage", "id": "next", "text": "wrong"}],
        }))
    async def page(method, params, *, response_model):
        if method == "thread/turns/list":
            return SimpleNamespace(data=client.thread_read.return_value.thread.turns, next_cursor=None)
        assert method == "thread/items/list" and params["turnId"] == "t"
        return SimpleNamespace(data=[SimpleNamespace(turn_id="t", item=i) for i in turn.items], next_cursor=None)

    client.request.side_effect = page
    if case == "unavailable":
        client.thread_read.side_effect = TimeoutError
    if case == "retry":
        client.thread_read.side_effect = [TimeoutError, client.thread_read.return_value]
    await sink.project_item(activity, completed=True)
    await sink.project_item(activity, completed=True)
    if case == "missing":
        client.thread_read.assert_not_awaited()
    else:
        client.thread_read.assert_awaited_with("child", include_turns=False)
        assert client.thread_read.await_count == (2 if case in {"unavailable", "superseded", "retry"} else 1)
    verified = case in {"verified", "same_second", "retry"}
    result = transcript.append.call_args.kwargs["payload"]["result"]
    assert result["data"]["agents"]["child"].get("message") == ("child-only" if verified else None)
    assert ("child-only" in result["text"]) == verified


@pytest.mark.anyio
async def test_native_compaction_records_only_one_confirmed_completion():
    output = SimpleNamespace(presentation=AsyncMock(), context=SimpleNamespace(cid="c", sid="s", turn_id="t"))
    transcript = Mock()
    activity = AsyncMock()
    sink = NativeOutput(output, transcript, Mock(), {}, {}, activity, set())
    item = api.ThreadItem.model_validate({
        "id": "compact", "type": "contextCompaction", "startedAtMs": 10, "completedAtMs": 117,
    })
    for completed in (False, False, True, True, False):
        await sink.project_item(item, completed=completed)
    assert [call.args[0].status for call in output.presentation.emit.await_args_list] == [
        "in_progress", "completed",
    ]
    assert activity.context_compaction.await_count == 2
    transcript.append.assert_called_once()
    assert transcript.append.call_args.args == ("context.compacted",)
    assert transcript.append.call_args.kwargs["payload"]["latency_ms"] == 107


@pytest.mark.anyio
@pytest.mark.parametrize(("stage", "expected"), [
    ("initialize", "failed"),
    ("baseline", "failed"),
    ("wrong-model", "failed"),
    ("rejected", "failed"),
    ("thread_compact", "unknown"),
    ("next_notification", "unknown"),
    ("request", "unknown"),
    ("inProgress", "unknown"),
    ("missing", "unknown"),
    ("failed", "failed"),
    ("completed", "completed"),
    ("__aexit__", "completed"),
])
async def test_manual_compaction_requires_new_terminal_record(tmp_path, monkeypatch, stage, expected):
    from protocol.eidos.errors import (
        InvalidParamsError,
        TransportClosedError,
    )

    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    cwd = str(tmp_path)
    ThreadBinding(tmp_path, cwd, "c", "s").resolve("thread")
    client = AsyncMock()
    client.__aenter__.return_value = client
    monkeypatch.setattr(native_api, "EidosClient", Mock(return_value=client))
    item = api.ThreadItem.model_validate({
        "id": "compact", "type": "contextCompaction", "startedAtMs": 10, "completedAtMs": 117,
    })
    previous = SimpleNamespace(id="previous", status=api.TurnStatus.completed, items=[item], error=None)
    client.thread_resume.return_value = SimpleNamespace(
        thread=SimpleNamespace(id="thread"), model="old" if stage == "wrong-model" else "local", model_provider="host",
    )
    client.next_notification.side_effect = [
        SimpleNamespace(payload=api.ThreadStatusChangedNotification.model_validate({
            "threadId": "thread", "status": {"type": status, "activeFlags": []},
        })) for status in ("active", "idle")
    ]
    turns = [previous]
    if stage != "missing":
        status = api.TurnStatus(stage) if stage in {"failed", "inProgress"} else api.TurnStatus.completed
        turns.append(SimpleNamespace(id="turn", status=status, items=[item], error=None))
    client.request.side_effect = [
        TransportClosedError("closed") if stage == "baseline" else SimpleNamespace(data=[previous], next_cursor=None),
        TransportClosedError("closed") if stage == "request" else SimpleNamespace(data=turns[::-1], next_cursor=None),
    ]
    if stage == "rejected":
        client.thread_compact.side_effect = InvalidParamsError(-32602, "invalid thread")
    elif stage in {"initialize", "thread_compact", "next_notification", "__aexit__"}:
        getattr(client, stage).side_effect = TransportClosedError("closed")

    events = [event async for event in NativeCompaction(runtime, cwd).stream(
        cid="c", sid="s", pref_config={
            "primary": {"enabled": True, "model": "local", "base_url": "http://127.0.0.1:9999/v1"},
        },
    )]
    assert [event.status for event in events] == ["started", expected]
    client.initialize.assert_awaited_once()
    assert client.thread_compact.await_count == (0 if stage in {"initialize", "baseline", "wrong-model"} else 1)
    if stage != "initialize":
        assert client.thread_resume.await_args.args[1]["excludeTurns"] is True
    if stage not in {"initialize", "wrong-model"}:
        assert client.request.await_args_list[0].args[1]["limit"] == 1
    if expected == "completed":
        assert (events[-1].turn_id, events[-1].item_id, events[-1].latency_ms) == ("turn", "compact", 107)


@pytest.mark.anyio
@pytest.mark.parametrize("case", ["complete", "cancel", "lost", "spoof"])
async def test_user_shell_only_submits_explicit_tui_input_once(tmp_path, case):
    kernel = NativeKernel(NativeRuntime(Path(sys.executable), tmp_path), Mock(), user_shell=True)
    ctx = SimpleNamespace(source="mcp" if case == "spoof" else "tui", cid="c", sid="s",
                          turn_id="local", session_state=Mock())
    execution = SimpleNamespace(context=ctx, goal=None, message="!echo ready | sort")
    sink = NativeOutput(AsyncMock(), Mock(), Mock(), {}, {}, AsyncMock(), set())
    client = Mock(request=AsyncMock(), submit_once=AsyncMock(), turn_interrupt=AsyncMock())
    start = api.TurnStartedNotification(thread_id="tid", turn=api.Turn.model_validate({
        "id": "shell", "status": "inProgress", "items": [],
    }))
    item = {
        "type": "commandExecution", "id": "cmd", "source": "userShell", "command": "echo ready | sort",
        "cwd": str(tmp_path), "commandActions": [], "aggregatedOutput": "ready\n",
        "exitCode": 0, "status": "completed",
    }
    end = api.TurnCompletedNotification(thread_id="tid", turn=api.Turn.model_validate({
        "id": "shell", "status": "completed", "items": [item],
    }))
    client.next_goal_notification = AsyncMock(side_effect=[
        SimpleNamespace(payload=start),
        asyncio.CancelledError() if case == "cancel" else SimpleNamespace(payload=end),
    ])
    with native_api.ReceiptStore() as store:
        client.receipts = store
        if case == "spoof":
            assert (await kernel._submit(client, "tid", execution, sink)).status == "failed"
            client.request.assert_not_awaited()
            assert store.turn("tid", "local") is None
            return
        if case == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await kernel._submit(client, "tid", execution, sink)
            client.turn_interrupt.assert_awaited_once_with("tid", "shell")
        elif case == "lost":
            client.request.side_effect = TimeoutError()
            for _ in range(2):
                assert (await kernel._submit(client, "tid", execution, sink)).status == "reconciliation_required"
        else:
            assert (await kernel._submit(client, "tid", execution, sink)).ok
            assert store.turn("tid", "local").turn_id == "shell"
            completed = sink.transcript.append.call_args
            assert completed.args == ("tool.completed",)
            data = completed.kwargs["payload"]["result"]["data"]
            assert data["output"] == "ready\n" and data["source"] == "userShell"
        client.request.assert_awaited_once()
        assert client.request.await_args.args == ("thread/shellCommand", {"threadId": "tid", "command": "echo ready | sort"})
        client.submit_once.assert_not_awaited()
        assert client.unregister_goal_operation.call_count == client.register_goal_operation.call_count


@pytest.mark.anyio
async def test_goal_preflight_failure_can_retry_but_unknown_result_cannot(tmp_path):
    kernel = NativeKernel(NativeRuntime(Path(sys.executable), tmp_path), Mock())
    context = SimpleNamespace(turn_id="key", cid="c", sid="s", session_state=Mock())
    execution = SimpleNamespace(context=context, goal=GoalRun("Test", 10))
    client = Mock(request=AsyncMock(), cancel_goal_operation=AsyncMock())
    client.request.side_effect = [
        SimpleNamespace(goal=SimpleNamespace(thread_id="tid")),
        SimpleNamespace(goal=None),
        SimpleNamespace(goal=None),
        TimeoutError(),
    ]
    route = Mock()
    route.active = None
    route.is_finished.return_value = False
    client.register_goal_operation.side_effect = [RuntimeError("busy"), route, route]
    sink = NativeOutput(AsyncMock(), Mock(), Mock(), {}, {}, AsyncMock(), set())
    with native_api.ReceiptStore() as store:
        client.receipts = store
        refused = await kernel._submit(client, "tid", execution, sink)
        assert refused.status == "failed" and refused.error and "已有目标" in refused.error
        assert store.turn("tid", "key") is None
        client.register_goal_operation.assert_not_called()
        assert (await kernel._submit(client, "tid", execution, sink)).status == "failed"
        assert store.turn("tid", "key") is None
        client.cancel_goal_operation.assert_not_awaited()
        for _ in range(2):
            assert (await kernel._submit(client, "tid", execution, sink)).status == "reconciliation_required"
        assert [call.args[0] for call in client.request.await_args_list] == [
            "thread/goal/get", "thread/goal/get", "thread/goal/get", "thread/goal/set",
        ]
        assert client.request.await_args.args[1] == {
            "threadId": "tid", "origin": "user", "objective": "Test", "tokenBudget": 10, "status": "active",
        }
        client.cancel_goal_operation.assert_awaited_once_with(route)
        assert client.unregister_goal_operation.call_count == 2


@pytest.mark.anyio
async def test_rejected_first_input_and_lost_start_receipt_recover_in_place(tmp_path, repository_root):
    from protocol.eidos.errors import TransportClosedError
    from agent.application.turns.context import (
        AgentContext,
        TurnContext,
    )
    from agent.application.turns.execution import TurnExecution
    from agent.ports import (
        OutputSession,
        TurnSessionContextPort,
    )
    from agent.protocol import TurnCoordinates
    from infrastructure.persistence.transcripts import (
        TranscriptReader,
        TranscriptWriter,
    )

    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if binary is None or not binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    runtime = NativeRuntime(binary, tmp_path / "kernel")
    cwd = str(tmp_path.resolve())
    path = tmp_path / "history.jsonl"
    history = Mock()
    history.read_transcript.side_effect = lambda sid: TranscriptReader(path).read()
    sessions = NativeSessions(runtime, history, lambda: cwd, TranscriptWriter, lambda sid: str(path))
    kernel = NativeKernel(runtime, history, sessions=sessions)
    binding = ThreadBinding(runtime.home, cwd, "cid", "sid")
    requests = []
    instructions = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            instructions.append("\n".join(m["content"] for m in body["messages"] if m["role"] == "system"))
            requests.append([m["content"] for m in body["messages"] if m["role"] == "user"])
            _send_chat_reply(self, body["model"], {"role": "assistant", "content": "confirmed"})

    def output(_, *, context, animate):
        return Mock(
            spec=OutputSession, context=context, open=AsyncMock(), close=AsyncMock(),
            activity=AsyncMock(), content=AsyncMock(), presentation=AsyncMock(),
        )

    async def run(key, text):
        context = TurnContext(
            agent=AgentContext.root("sid"), cid="cid", sid="sid", turn_id=key, source="test",
            model="local", cwd=cwd, permissions=PermissionSettings("read-only", "never"),
            session_context=Mock(spec=TurnSessionContextPort, animate=False),
            transcript_path=str(path), transcript_factory=TranscriptWriter,
        )
        execution = TurnExecution(context, text, system_message="session-note", additional_context=("hook-note",))
        return await kernel.run(execution, profile, {}, output)

    start = native_api.EidosClient.turn_start
    completed = []

    async def lose_response(client, *args, **kwargs):
        started = await start(client, *args, **kwargs)
        completed.append((await client.wait_for_turn_completed(started.turn.id)).turn.id)
        raise TransportClosedError("lost start acknowledgement")

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        profile = {"primary": {
            "enabled": True, "provider": "local", "model": "local", "route": "chat_completions",
            "base_url": f"http://127.0.0.1:{server.server_port}/v1",
        }}
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            async with asyncio.timeout(30):
                rejected = await run("first", "x" * 1_048_577)
                assert rejected.status == "failed" and rejected.reason == "input_rejected"
                assert binding.resolve() is None and not requests
                with patch.object(native_api.EidosClient, "turn_start", lose_response):
                    assert (await run("second", "corrected")).status == "reconciliation_required"
                tid = binding.resolve()
                assert tid and len(completed) == 1
                assert len(requests) == 1 and requests[0][-1] == "corrected"
                assert "x" * 100 not in str(requests[0])
                coordinates = TurnCoordinates("cid", "sid", "second")
                confirmed = await sessions.reconcile_turn(coordinates)
                assert confirmed and confirmed.status == "completed" and confirmed.recovered_reply == "confirmed"
                again = await sessions.reconcile_turn(coordinates)
                assert again and not again.recovered_reply
                with native_api.ReceiptStore(str(runtime.home / "receipts.sqlite3")) as store:
                    assert store.turn(tid, "second").state == "unknown"
                    assert sessions._boundary(store, tid, "second") == completed[0]
                assert (await run("third", "x" * 1_048_577)).status == "failed"
                assert binding.resolve() == tid
                assert (await run("fourth", "continue")).ok
                assert binding.resolve() == tid and len(requests) == 2
                for prompt in instructions:
                    assert prompt.count(runtime.conversation_instructions()) == 1
                    assert prompt.count("session-note\nhook-note") == 1
        finally:
            await sessions.close()
            server.shutdown()
            worker.join()


@pytest.mark.anyio
async def test_unknown_receipt_does_not_resubmit(tmp_path):
    kernel = NativeKernel(NativeRuntime(Path(sys.executable), tmp_path), Mock())
    execution = SimpleNamespace(context=SimpleNamespace(turn_id="key", cid="c", sid="s", session_state=Mock()), message="hello", input_payload={}, goal=None)
    client = AsyncMock()
    client.receipts = Mock()
    client.receipts.turn.return_value = None
    sink = AsyncMock()
    sink.finish.return_value = RunResult(status="reconciliation_required")
    client.submit_once.return_value = native_api.TurnSubmission(None, False)
    await kernel._submit(client, "tid", execution, sink)
    client.submit_once.assert_awaited_once_with(
        "tid", "key", [{"type": "text", "text": "hello"}], {"clientUserMessageId": "key"},
    )
    execution.context.session_state.observe_kernel_turn.assert_called_once_with("c", "s", "key", terminal=False)
    client.turn_start.assert_not_awaited()
    client.receipts.turn.assert_called_once_with("tid", "key")
    client.request.assert_not_awaited()
    sink.finish.assert_awaited_once_with(None)


@pytest.mark.anyio
async def test_device_instructions_do_not_add_a_second_skill_root(tmp_path):
    base = tmp_path / "schematic" / "skills"
    (base / "bundled").mkdir(parents=True)
    (base / "desktop").mkdir()
    runtime = NativeRuntime.discover(tmp_path, tmp_path, sky_server=AsyncMock())
    client = Mock(request=AsyncMock())
    await runtime.skills_config(client, str(tmp_path))
    client.request.assert_awaited_once_with(
        "skills/extraRoots/set", {"extraRoots": [str((base / "bundled").resolve())]},
        response_model=api.SkillsExtraRootsSetResponse,
    )


requires_desktop_cli = pytest.mark.skipif(
    sys.platform not in {"darwin", "win32"}, reason="The desktop CLI requires macOS or Windows",
)


def _send_chat_reply(handler: BaseHTTPRequestHandler, model: str, reply: dict) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.end_headers()
    stop = "tool_calls" if "tool_calls" in reply else "stop"
    for delta, reason in ((reply, None), ({}, stop)):
        chunk = {
            "id": "chatcmpl-local", "object": "chat.completion.chunk", "created": 1, "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
        }
        handler.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
    handler.wfile.write(b"data: [DONE]\n\n")


@pytest.mark.anyio
async def test_native_sky_catalog_approval_and_reset(tmp_path, repository_root):
    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if binary is None or not binary.is_file() or not os.environ.get("SKY_TEST_ROOT"):
        pytest.skip("Requires EIDOS_SERVER_BIN and staged SKY_TEST_ROOT")
    root = Path(os.environ["SKY_TEST_ROOT"]).resolve()
    manifest = verify_sky_manifest(root, native_target())
    assert manifest.isolated_browser
    sidecar = sky.SkyRuntime(tmp_path)
    sidecar.bundle = sky.SkyBundle(root / NODE, root / ENTRY, isolated_browser=True, primary_desktop=False)
    with patch.object(sky, "installer_available", return_value=True):
        config = await sidecar.server(enabled=True, computer=True)
    runtime = NativeRuntime(binary, tmp_path / "kernel", sky_server=AsyncMock(return_value=config))
    history = Mock()
    history.read_transcript.return_value = []
    dialog = AsyncMock()
    dialog.request_elicitation.return_value = ElicitationResponse("accept", (("scope", "scripts"),))
    kernel = NativeKernel(runtime, history, dialog)
    calls = [
        ("js", {"code": "var prior=42; nodeRepl.write([prior,(await browser.tabs()).length])"}),
        ("js_reset", {}),
        ("js", {"code": "nodeRepl.write(typeof prior)"}),
    ]
    catalogs, outputs = [], []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            index = len(catalogs)
            catalogs.append({
                tool["function"]["name"]: tool["function"]["description"] for tool in body["tools"]
                if tool.get("function", {}).get("name", "").startswith("mcp__cua_repl__")
            })
            outputs.append([msg["content"] for msg in body["messages"] if msg["role"] == "tool"])
            reply = {"role": "assistant", "content": "done"}
            if index < len(calls):
                name, args = calls[index]
                reply = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": f"device_{index}", "type": "function",
                    "function": {"name": "mcp__cua_repl__" + name, "arguments": json.dumps(args)},
                }]}
            _send_chat_reply(self, body["model"], reply)

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        worker = threading.Thread(target=model.serve_forever, daemon=True)
        worker.start()
        try:
            context = SimpleNamespace(
                cwd=str(tmp_path), cid="client", sid="session", session_state=None, turn_id="device",
                source="tui", agent=SimpleNamespace(agent_id="root", depth=0),
                permissions=PermissionSettings("read-only", "on-request"),
            )
            host = HostCallbacks(context, {"primary": {
                "enabled": True, "base_url": f"http://127.0.0.1:{model.server_port}/v1",
                "model": "mock", "route": "chat_completions",
            }}, dialog)
            sink = NativeOutput(AsyncMock(), Mock(), Mock(), {}, {}, AsyncMock(), set(), host=host)
            execution = SimpleNamespace(
                context=context, message="check", system_message="", additional_context=(), input_payload={}, goal=None,
            )
            async with asyncio.timeout(40):
                result = await kernel._execute(execution, host, sink)
            assert result.ok, result.error
        finally:
            model.shutdown()
            worker.join()
    assert len(catalogs) == 4
    for catalog in catalogs:
        assert set(catalog) == {"mcp__cua_repl__js", "mcp__cua_repl__js_reset"}
        assert "browser.tabs()" in catalog["mcp__cua_repl__js"]
    assert "[42,0]" in outputs[1][-1] and "undefined" in outputs[3][-1], outputs
    assert host.active_turn is None and host.sky_used and sink.sky_used
    assert dialog.request_elicitation.await_count == 2


@pytest.mark.anyio
async def test_websocket_native_server_authentication_and_reconnect(tmp_path, repository_root, monkeypatch):
    from unittest.mock import call

    from agent.adapters.protocol.native_history import recorded_turn
    from protocol.eidos.connection import DirectConnection
    from protocol.eidos.errors import TransportClosedError

    local = NativeRuntime.discover(repository_root, tmp_path)
    if not local.binary or not local.binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    cwd = str(tmp_path.resolve())
    token = tmp_path / "ws.token"
    token.write_text(secrets.token_urlsafe(), encoding="ascii")
    token.chmod(0o600)
    env = {name: value for name, value in os.environ.items() if name in {"PATH", "SYSTEMROOT", "TEMP", "TMPDIR"}}
    env.update(HOME=cwd, AGENT_HOME=cwd, USERPROFILE=cwd)
    started, release = threading.Event(), threading.Event()
    requests = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body["model"])
            started.set()
            if release.wait(20):
                _send_chat_reply(self, body["model"], {"role": "assistant", "content": "confirmed"})

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        profile = {"primary": {
            "enabled": True, "provider": "local", "model": "local", "route": "chat_completions",
            "base_url": f"http://127.0.0.1:{server.server_port}/v1",
        }}
        startup = await local.configure(cwd, profile, None)
        options = [part for override in startup.config_overrides for part in ("-c", override)]
        proc = await asyncio.create_subprocess_exec(
            startup.server_bin, *options, "--listen", "ws://127.0.0.1:0", "--ws-auth", "capability-token",
            "--ws-token-file", str(token), cwd=tmp_path, env=env, stderr=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
        )
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            async with asyncio.timeout(30):
                while line := await proc.stderr.readline():
                    if match := re.search(rb"ws://127\.0\.0\.1:\d+", line):
                        url = match[0].decode()
                        break
                else:
                    pytest.fail("未收到原生服务监听地址")

                # 原生服务仅监听回环 WS。测试只替换 TLS 终结点，鉴权、协议和断线均走真实内核。
                def connect_to_kernel(endpoint, **options):
                    assert endpoint == "wss://kernel.invalid/v1/eidos/ws"
                    return DirectConnection(f"{url}/v1/eidos/ws", **options)

                monkeypatch.setattr("protocol.eidos.connection.DirectConnection", connect_to_kernel)
                secret = token.read_text(encoding="ascii")
                provider = AsyncMock(side_effect=["invalid", secret, secret])
                runtime = local.cloud("https://kernel.invalid", provider)
                runtime.home.mkdir(parents=True)
                config = await runtime.configure(cwd, {}, None)
                assert secret not in repr(config)
                connection = NativeConnection(config, {"cwd": cwd})
                try:
                    await connection.open(runtime.home)
                    assert provider.await_args_list == [call(None), call("invalid")]
                    client = connection.client
                    thread = await client.thread_start({})
                    connection.verify_permissions(thread, restoring=False)
                    tid = connection.tid = thread.thread.id
                    items = [{"type": "text", "text": "once"}]
                    start = await client.submit_once(tid, "key", items, {})
                    assert start.submitted and start.turn_id
                    assert await asyncio.to_thread(started.wait, 10)
                    connection.host = SimpleNamespace(active_turn=(tid, start.turn_id))
                    # 切断真实传输，模型继续等待，订阅原轮次后才允许它完成。
                    await client.connection.socket.close()
                    with pytest.raises(TransportClosedError):
                        await client.wait_for_turn_completed(start.turn_id)
                    await connection.reconnect(runtime, tid, start.turn_id)
                    assert provider.await_args_list == [call(None), call("invalid"), call(None)]
                    fresh = connection.client
                    active = await recorded_turn(fresh, fresh.receipts, tid, "key", include_active=True)
                    assert active.id == start.turn_id and active.status.value == "inProgress"
                    release.set()
                    done = await fresh.wait_for_turn_completed(start.turn_id)
                    assert done.turn.id == start.turn_id and done.turn.status.value == "completed"
                    repeated = await fresh.submit_once(tid, "key", items, {})
                    assert not repeated.submitted and repeated.turn_id == start.turn_id
                    assert requests == ["local"] and not fresh.events.turns
                finally:
                    await connection.close()
        finally:
            release.set()
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            server.shutdown()
            worker.join()


@pytest.mark.anyio
@pytest.mark.parametrize("interactive", [False, True])
async def test_kernel_only_offers_questions_with_an_input_surface(tmp_path, repository_root, interactive):
    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if binary is None or not binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    runtime = NativeRuntime(binary, tmp_path / "kernel")
    history = Mock()
    history.read_transcript.return_value = []
    dialog = AsyncMock() if interactive else None
    sent = Mock()
    if dialog is not None:
        dialog.request_elicitation.return_value = ElicitationResponse(
            "accept", (("target", "B"), ("branch", "Custom")), notes=(("target", "Only on staging"),),
            other_answers=("branch",), on_sent=sent,
        )
    kernel = NativeKernel(runtime, history, dialog)
    catalogs = []
    answers = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            names = {tool.get("function", {}).get("name") for tool in body["tools"]}
            catalogs.append("request_user_input" in names)
            answers.extend(json.loads(msg["content"]) for msg in body["messages"] if msg["role"] == "tool")
            reply = {"role": "assistant", "content": "done"}
            if catalogs[0] and len(catalogs) == 1:
                arguments = {"questions": [{
                    "id": key, "question": f"Choose a {key}", "header": key.title(),
                    "options": [
                        {"label": "A", "description": "First"},
                        {"label": "B", "description": "Second"},
                    ],
                } for key in ("target", "branch", "region")]}
                reply = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": "ask", "type": "function",
                    "function": {"name": "request_user_input", "arguments": json.dumps(arguments)},
                }]}
            _send_chat_reply(self, body["model"], reply)

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        worker = threading.Thread(target=model.serve_forever, daemon=True)
        worker.start()
        try:
            context = SimpleNamespace(
                cwd=str(tmp_path), cid="client", sid="session", session_state=None, turn_id="question",
                source="tui", agent=SimpleNamespace(agent_id="root", depth=0), permissions=PermissionSettings("read-only", "never"),
            )
            host = HostCallbacks(context, {"primary": {
                "enabled": True, "base_url": f"http://127.0.0.1:{model.server_port}/v1",
                "model": "mock", "route": "chat_completions",
            }}, dialog)
            sink = NativeOutput(AsyncMock(), Mock(), Mock(), {}, {}, AsyncMock(), set(), host=host)
            execution = SimpleNamespace(
                context=context, message="ask", system_message="", additional_context=(), input_payload={}, goal=None,
            )
            async with asyncio.timeout(15):
                result = await kernel._execute(execution, host, sink)
            assert result.ok, result.error
        finally:
            model.shutdown()
            worker.join()
    assert catalogs == ([True, True] if interactive else [False])
    assert sent.call_count == int(interactive)
    if dialog is not None:
        dialog.request_elicitation.assert_awaited_once()
        request = dialog.request_elicitation.await_args.args[0]
        assert request.origin == "user_input"
        assert not request.is_blocking
        field = request.fields[0]
        assert field.allow_other and field.choices == (("A", "A"), ("B", "B"))
        assert field.choice_descriptions == (("A", "First"), ("B", "Second"))
        assert answers == [{"answers": {
            "target": {"answers": ["B", "user_note: Only on staging"]},
            "branch": {"answers": ["None of the above", "user_note: Custom"]},
            "region": {"answers": []},
        }}]
    else:
        assert not answers


@requires_desktop_cli
@pytest.mark.parametrize("scenario", [
    "chat", pytest.param("javascript", marks=pytest.mark.sky_runtime), "collaboration", "mcp",
])
def test_installed_cli_chat_uses_local_profile_without_persisting_credentials(tmp_path, repository_root, scenario):
    import tomlkit

    from tests.external_mcp.fixtures import (
        FixtureSpec,
        read_facts,
    )

    tmp_path = tmp_path.resolve()
    runtime = NativeRuntime.discover(repository_root, tmp_path)
    if runtime.binary is None or not runtime.binary.is_file():
        pytest.skip("Requires the native host binary")
    observed = []
    catalogs = []
    outputs = []
    peer_events = []
    javascript = scenario == "javascript"
    collaboration = scenario == "collaboration"
    external = scenario == "mcp"
    fixture = FixtureSpec(tmp_path, "sample", repository=repository_root)

    def peer_reply(messages):
        incoming = [str(m["content"]) for m in messages if m["role"] == "user"]
        if len(observed) > 9 or any("Agent errored:" in text for text in incoming):
            return {"role": "assistant", "content": "missing-peer-result"}
        if any("Sender: /root/verify" in text and "followup-proof-85" in text for text in incoming):
            peer_events.append("second-delivered")
            return {"role": "assistant", "content": "local-chat-ok"}
        if any("Task name: /root/verify" in text and "next-request" in text for text in incoming):
            peer_events.append("second-received")
            return {"role": "assistant", "content": "followup-proof-85"}
        if any("Task name: /root/verify" in text and "child-request" in text for text in incoming):
            peer_events.append("received")
            return {"role": "assistant", "content": "child-proof-42"}
        if len(observed) == 1:
            name = "spawn_agent"
            arguments = {"task_name": "verify", "message": "child-request", "fork_turns": "none"}
        elif "delivered" not in peer_events and any(
            "Sender: /root/verify" in text and "child-proof-42" in text for text in incoming
        ):
            peer_events.append("delivered")
            name = "followup_task"
            arguments = {"target": "verify", "message": "next-request"}
        else:
            name = "wait_agent"
            arguments = {"timeout_ms": 10000}
        return {"role": "assistant", "tool_calls": [{
            "index": 0, "id": f"peer_{len(observed)}", "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)},
        }]}

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            observed.append((self.path, self.headers.get("Authorization"), body["model"]))
            names = {tool.get("function", {}).get("name") for tool in body.get("tools", [])}
            catalogs.append(names)
            outputs.extend(str(message.get("content")) for message in body["messages"] if message["role"] == "tool")
            response = {"role": "assistant", "content": "local-chat-ok"}
            if collaboration:
                response = peer_reply(body["messages"])
            elif external and len(observed) == 1 and "mcp__sample__ping" in names:
                response = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": "call_ping", "type": "function",
                    "function": {"name": "mcp__sample__ping", "arguments": json.dumps({"value": "mcp-roundtrip"})},
                }]}
            elif javascript and len(observed) == 1 and "mcp__cua_repl__js" in names:
                code = "console.log(123 * 456)"
                response = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": "call_js", "type": "function",
                    "function": {"name": "mcp__cua_repl__js", "arguments": json.dumps({"code": code})},
                }]}
            _send_chat_reply(self, body["model"], response)

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        endpoint = f"http://127.0.0.1:{model.server_port}/v1"
        extensions = tomlkit.dumps({"mcp_servers": {"sample": {
            "command": sys.executable, "args": list(fixture.arguments()), "cwd": str(repository_root),
            "enabled": True, "default_tools_approval_mode": "approve",
        }}}) if external else ""
        (tmp_path / "config.toml").write_text(
            'sandbox_mode = "read-only"\napproval_policy = "never"\n'
            f'model_provider = "profile"\n[features]\njs_repl = {str(javascript).lower()}\n'
            f'subagents = {str(javascript or collaboration).lower()}\n'
            f'request_permissions_tool = {str(javascript).lower()}\n'
            '[model_providers.profile]\nkind = "openai_compatible"\n'
            'model = "original"\nroute = "chat_completions"\napi_key = "credential-sentinel"\n'
            f'base_url = "{endpoint}"\n{extensions}', encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "TEMP", "TMPDIR", "TMP", "LANG", "SYSTEMROOT", "COMSPEC", "PATHEXT", "SHELL",
            "PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432",
            "ZYRA_BIN", "ZYRA_INSTALL_ROOT",
        }}
        env.setdefault("ZYRA_INSTALL_ROOT", str(tmp_path / "Zyra" / const.APP_NAME.capitalize()))
        env.update({
            "HOME": str(tmp_path), "USERPROFILE": str(tmp_path),
            f"{const.APP_NAME.upper()}_HOME": str(tmp_path), STATE_HOME_ENV: str(tmp_path),
            "EIDOS_HOME": str(tmp_path / "kernel"), "EIDOS_SERVER_BIN": str(runtime.binary),
        })
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        try:
            result = subprocess.run(
                [sys.executable, str(repository_root / "main.py"), "exec", "--model", "override", "--json", "hello"],
                cwd=tmp_path, env=env, capture_output=True, timeout=45,
            )
        finally:
            model.shutdown()
            thread.join()
    assert result.returncode == 0, (result.stdout[-400:], result.stderr[-400:])
    assert catalogs
    if collaboration:
        assert peer_events == ["received", "delivered", "second-received", "second-delivered"]
        assert "spawn_agent" in catalogs[0]
        transcript, = (tmp_path / "sessions").rglob("session-*.jsonl")
        entries = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines()]
        results = [
            entry["payload"]["result"]["data"]["agents"] for entry in entries
            if entry["event"] == "tool.completed" and entry["payload"]["name"] == "agent_completed"
        ]
        assert len({target for agents in results for target in agents}) == 1
        assert [state.get("message") for agents in results for state in agents.values()] == [
            "child-proof-42", "followup-proof-85",
        ]
    for names in catalogs:
        if not collaboration:
            assert ("spawn_agent" in names) == javascript, ", ".join(sorted(names))
        assert {"apply_patch", "update_plan"} <= names
        assert "request_permissions" not in names
        assert not names.intersection({"computer", "cua_repl_js", "cua_repl_js_reset"})
        assert {"mcp__cua_repl__js", "mcp__cua_repl__js_reset"}.issubset(names) == javascript
    if javascript:
        # 单次执行没有交互审批，不能代答允许。
        assert len(outputs) == 1 and "56088" not in outputs[0], outputs
    if external:
        assert "mcp__sample__ping" in catalogs[0]
        assert "无法向模型提供 MCP".encode() not in result.stderr + result.stdout
        assert len(outputs) == 1 and "mcp-roundtrip" in outputs[0], outputs
        assert sum(fact.event == "tool.started" for fact in read_facts(fixture.facts_path)) == 1
    if not collaboration:
        assert len(observed) == (2 if javascript or external else 1)
    assert set(observed) == {("/v1/chat/completions", "Bearer credential-sentinel", "override")}
    assert b"local-chat-ok" in result.stdout
    assert b"credential-sentinel" not in result.stdout + result.stderr
    databases = list(tmp_path.rglob("runtime.db"))
    assert databases
    for path in databases:
        with sqlite3.connect(path) as db:
            commands = db.execute("SELECT command_json FROM run_snapshots").fetchall()
        assert commands and "credential-sentinel" not in repr(commands)


@requires_desktop_cli
@pytest.mark.anyio
async def test_kernel_skill_catalog_is_scoped_to_workspace(tmp_path, repository_root):
    runtime = NativeRuntime.discover(repository_root, tmp_path)
    if runtime.binary is None or not runtime.binary.is_file():
        pytest.skip("Requires the native host binary")
    workspace = tmp_path.resolve() / "workspace"
    bundled = tmp_path.resolve() / "bundled"
    other = tmp_path.resolve() / "other"
    other.mkdir()
    for root, name in (
        (workspace / ".agents" / "skills", "local-example"),
        (bundled, "common-example"),
        (bundled, "LOCAL-EXAMPLE"),
    ):
        directory = root / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Testing.\n---\nBody.\n", encoding="utf-8",
        )
    runtime = NativeRuntime(runtime.binary, tmp_path / "kernel", bundled_skills=bundled)
    skills = await runtime.list_skills(str(workspace))
    assert sum(item.name.casefold() == "local-example" for item in skills) == 1
    catalog = {item.name: item for item in skills}
    assert catalog["local-example"].source == "project"
    assert catalog["local-example"].description == "Testing."
    assert catalog["common-example"].source == "bundled"
    names = {item.name for item in await runtime.list_skills(str(other))}
    assert "common-example" in names
    assert "local-example" not in names


@requires_desktop_cli
@pytest.mark.anyio
async def test_installed_runtime_mcp_resume_compact_delete(tmp_path, repository_root):
    runtime = NativeRuntime.discover(repository_root, tmp_path)
    if runtime.binary is None or not runtime.binary.is_file():
        pytest.skip("Requires the native host binary")
    requests = []
    # 拒绝信息也可能包含原始命令。随机文件内容只会在命令实际执行时返回。
    marker = "启动输出-local-execution-ok-" + secrets.token_hex(6)
    (tmp_path / "probe.txt").write_text(marker, encoding="utf-8-sig")
    read_command = "Get-Content -LiteralPath probe.txt" if sys.platform == "win32" else "cat probe.txt"

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            assert self.path == "/v1/responses"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def emit(kind, **payload):
                event = json.dumps({"type": kind, **payload})
                self.wfile.write(f"event: {kind}\ndata: {event}\n\n".encode())

            index = str(len(requests))
            text = "reply-" + index
            response = {"id": "resp_" + index, "status": "in_progress", "output": []}
            item = {"id": "msg_" + index, "type": "message", "role": "assistant", "content": []}
            emit("response.created", response=response)
            if index == "1":
                item = {"id": "fc_1", "type": "function_call", "name": "exec_command", "call_id": "probe", "arguments": ""}
                emit("response.output_item.added", output_index=0, item=item)
                item["arguments"] = json.dumps({"cmd": read_command})
                emit("response.function_call_arguments.delta", output_index=0, item_id=item["id"], delta=item["arguments"])
                emit("response.function_call_arguments.done", output_index=0, item_id=item["id"], arguments=item["arguments"])
            else:
                emit("response.output_item.added", output_index=0, item=item)
                emit("response.output_text.delta", output_index=0, item_id=item["id"], content_index=0, delta=text)
                item["content"].append({"type": "output_text", "text": text})
            emit("response.output_item.done", output_index=0, item=item)
            response.update(status="completed", output=[item], usage={"input_tokens": 8, "output_tokens": 2, "total_tokens": 10})
            emit("response.completed", response=response)

    tmp_path = tmp_path.resolve()
    runtime = NativeRuntime(runtime.binary, tmp_path / "kernel")
    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        thread = threading.Thread(target=model.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{model.server_port}/v1"
        for name in ("allowed-example", "hidden-example"):
            directory = tmp_path / ".agents" / "skills" / name
            directory.mkdir(parents=True)
            (directory / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: {name} description\n---\nSample.\n", encoding="utf-8",
            )
        (tmp_path / "config.toml").write_text(
            'model_provider = "local"\n[model_providers.local]\nkind = "openai"\n'
            f'model = "local-test"\nroute = "responses"\nbase_url = "{endpoint}"\n'
            '[skills]\nenabled = ["allowed-example", "hidden-example"]\ndisabled = ["hidden-example"]\n', encoding="utf-8",
        )
        env = {
            **os.environ, f"{const.APP_NAME.upper()}_HOME": str(tmp_path), STATE_HOME_ENV: str(tmp_path),
            "EIDOS_HOME": str(runtime.home), "EIDOS_SERVER_BIN": str(runtime.binary),
        }
        server = StdioServerParameters(
            command=sys.executable, args=[str(repository_root / "main.py"), "mcp-server"],
            env=env, cwd=tmp_path,
        )
        try:
            async with asyncio.timeout(60):
                async with stdio_client(server) as streams, ClientSession(*streams) as client:
                    await client.initialize()
                    first = (await client.call_tool("agent_execute", {"prompt": "first"})).structuredContent
                    assert first["assistant_text"] == "reply-2"
                    prompt = json.dumps(requests[0])
                    # 内核可按提示预算省略描述，目录仍须包含唯一的可选技能及其入口。
                    assert prompt.count("- allowed-example:") == 1
                    assert "allowed-example/SKILL.md" in prompt.replace("\\", "/").replace("//", "/")
                    assert "hidden-example" not in prompt
                    assert "webapp-testing" not in prompt
                    assert "exec_command" in {spec.get("name") for spec in requests[0]["tools"]}
                    outputs = [
                        str(item["output"]) for item in requests[1]["input"]
                        if item.get("type") == "function_call_output" and item.get("call_id") == "probe"
                    ]
                    assert len(outputs) == 1
                    assert outputs[0].count(marker) == 1
                    sid = first["session_id"]
                    second = (await client.call_tool("agent_execute", {"prompt": "second", "session_id": sid})).structuredContent
                    assert second["assistant_text"] == "reply-3"
                    assert second["usage"]["total_tokens"] == 10
                    assert "reply-2" in json.dumps(requests[2])
                with sqlite3.connect(runtime.home / "threads.sqlite3") as db:
                    [(cwd, cid)] = db.execute("SELECT cwd,cid FROM threads WHERE sid=?", (sid,)).fetchall()
                from protocol.eidos.client import (
                    EidosClient,
                    ReceiptStore,
                )

                preferences = {"primary": {
                    "enabled": True, "base_url": endpoint, "model": "local-test", "route": "responses",
                }}
                runtime = NativeRuntime(runtime.binary, runtime.home, lambda: preferences)
                source = ThreadBinding(runtime.home, cwd, cid, sid).resolve()
                with sqlite3.connect(runtime.home / "receipts.sqlite3") as db:
                    keys = db.execute(
                        "SELECT token,turn FROM receipts WHERE kind='turn' AND thread=? ORDER BY rowid",
                        (source,),
                    ).fetchall()
                (first_key, first_turn), (second_key, _) = keys
                history = Mock()
                history.read_transcript.return_value = [
                    TranscriptEntry("t", "message.created", sid, key, "user", {"content": message})
                    for key, message in ((first_key, "first"), (second_key, "second"))
                ]
                sessions = NativeSessions(runtime, history, lambda: cwd, Mock(), str)
                args = dict(cid=cid, sid=sid, request_id="branch", before_turn_id=second_key, prompt_source="server")
                fork = await sessions.fork_session(**args)
                assert await sessions.fork_session(**args) == fork
                child = ThreadBinding(runtime.home, cwd, fork.cid, fork.sid).resolve()
                assert child and child != source and fork.prompt.message == "second"
                with ReceiptStore(str(runtime.home / "receipts.sqlite3")) as store:
                    config = await runtime.configure(cwd, preferences, store, operation="fork")
                    async with EidosClient(config) as kernel:
                        await kernel.initialize()
                        turns = (await kernel.thread_read(child, include_turns=True)).thread.turns
                        assert [turn.id for turn in turns] == [first_turn]
                        assert any(item.root.type == "commandExecution" for item in turns[0].items)
                        assert len(requests) == 3
                        await kernel.thread_resume(child, {"cwd": cwd, "sandbox": "read-only"})
                        target = {"type": "custom", "instructions": "Review the last change"}
                        ticket = await kernel.review_once(child, "audit", target)
                        output = SimpleNamespace(presentation=AsyncMock(), content=AsyncMock())
                        sink = NativeOutput(output, Mock(), Mock(), {}, {}, AsyncMock(), set())
                        result = await sink.stream(kernel, ticket.turn_id)
                        assert result.ok and result.assistant_text == "reply-4"
                        assert not (await kernel.review_once(child, "audit", target)).submitted
                        assert len(requests) == 4
                await sessions.delete(ThreadDeletionRequest("delete-fork", ThreadDeletionTarget(fork.cid, fork.sid)))
                with sqlite3.connect(runtime.home / "forks.sqlite3") as db:
                    assert db.execute("SELECT * FROM lineage").fetchall() == []
                await _verify_connection_lifecycle(runtime, sessions, history, preferences, cwd, cid, sid)
                compact = NativeCompaction(runtime, cwd, sessions)
                events = [event async for event in compact.stream(cid=cid, sid=sid, pref_config={
                    "primary": {"enabled": True, "base_url": endpoint, "model": "local-test", "route": "responses"},
                })]
                assert [event.status for event in events] == ["started", "completed"], events[-1].message
                assert events[-1].turn_id and events[-1].item_id
                assert not sessions.connections
                await _verify_goal(runtime, sessions, history, preferences, cwd, cid, sid, requests)
                sessions = NativeSessions(runtime, Mock(), lambda: cwd, Mock(), Mock())
                request = ThreadDeletionRequest("test", ThreadDeletionTarget(cid, sid))
                assert await sessions.delete(request) == await sessions.recover(request)
                assert ThreadBinding(runtime.home, cwd, cid, sid).resolve() is None
        finally:
            model.shutdown()
            thread.join()


@contextlib.contextmanager
def _native_terminal(
    tmp_path, repository_root, handler, *, model, route, mcp_servers=None, arguments=(), features=None,
):
    import tomlkit

    from tests.fixtures import public_identifiers as published
    from tests.fixtures.interactive_login import seed_interactive_login
    from tests.pty import (
        PtyKey,
        spawn_terminal,
    )

    root = tmp_path.resolve()
    workspace = root / "workspace"
    workspace.mkdir(exist_ok=True)
    seed_interactive_login(root / "state")
    runtime = NativeRuntime.discover(repository_root, root)
    if runtime.binary is None or not runtime.binary.is_file():
        pytest.skip("Requires the native host binary")
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "TEMP", "TMPDIR", "TMP", "LANG", "SYSTEMROOT", "COMSPEC", "PATHEXT", "SHELL",
        "PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432",
    }}
    env.update({
        "HOME": str(root), "USERPROFILE": str(root), published.CONFIG_HOME_ENV: str(root),
        STATE_HOME_ENV: str(root / "state"), published.DISABLE_UPDATE_ENV: "1",
        "EIDOS_SERVER_BIN": str(runtime.binary), "EIDOS_HOME": str(root / "kernel"),
    })
    if features and features.get("js_repl"):
        env.update({key: os.environ[key] for key in ("ZYRA_BIN", "ZYRA_INSTALL_ROOT") if key in os.environ})
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        config = {
            "model_provider": "local", "sandbox_mode": "read-only", "approval_policy": "on-request",
            "model_providers": {"local": {
                "kind": "openai" if route == "responses" else "openai_compatible",
                "model": model, "route": route, "api_key": "unused",
                "base_url": f"http://127.0.0.1:{server.server_port}/v1", "reasoning_effort": "high",
            }},
            "features": {"computer": False, "js_repl": False, **(features or {})},
        }
        if mcp_servers:
            config["mcp_servers"] = mcp_servers
        (root / "config.toml").write_text(tomlkit.dumps(config), encoding="utf-8")
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            argv = [sys.executable, str(repository_root / "main.py"), *arguments]
            with spawn_terminal(argv, cwd=workspace, env=env) as term:
                term.wait_for_screen_text("Press enter to continue", timeout=20)
                term.send_key(PtyKey.ENTER)
                term.wait_for_screen_text(model, timeout=20)
                yield term
                term.write_user_text("/quit")
                term.send_key(PtyKey.ENTER)
                assert term.wait_for_exit(timeout=15) == 0
                assert "Work may still be running" not in term.screen.snapshot().visible_text
        finally:
            server.shutdown()
            worker.join()


@requires_desktop_cli
@pytest.mark.pty_acceptance
def test_chat_permission_decline_is_delivered_to_the_model(tmp_path, repository_root):
    from tests.pty import PtyKey

    requests = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            if len(requests) == 1:
                reply = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": "perm", "type": "function",
                    "function": {"name": "request_permissions", "arguments": json.dumps({
                        "permissions": {"network": {"enabled": True}}, "reason": "check-network-grant",
                    })},
                }]}
            else:
                reply = {"role": "assistant", "content": "permission-receipt-returned"}
            _send_chat_reply(self, body["model"], reply)

    with _native_terminal(
        tmp_path, repository_root, Model, model="chat-check", route="chat_completions",
        features={"request_permissions_tool": True},
    ) as term:
        term.write_user_text("check permission")
        term.send_key(PtyKey.ENTER)
        term.wait_for_screen_text("check-network-grant", timeout=20)
        term.wait_for_screen_text("No, continue without permissions", timeout=10)
        term.send_key(PtyKey.ESCAPE)
        term.wait_for_screen_text("permission-receipt-returned", timeout=20)
    assert len(requests) == 2
    names = {tool["function"]["name"] for tool in requests[0]["tools"]}
    assert {"request_permissions", "create_goal", "get_goal", "update_goal"} <= names
    result, = (m for m in requests[1]["messages"] if m["role"] == "tool")
    assert result["tool_call_id"] == "perm"
    receipt = json.loads(result["content"])
    assert receipt["scope"] == "turn"
    assert not any(receipt["permissions"].values())


@requires_desktop_cli
@pytest.mark.pty_acceptance
def test_goal_budget_stop_is_one_notice_with_settled_usage(tmp_path, repository_root):
    from tests.pty import PtyKey

    requests = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            response = {"id": f"resp_{len(requests)}"}
            item = {
                "id": f"msg_{len(requests)}", "type": "message", "role": "assistant",
                "content": [{"type": "output_text", "text": "goal step"}],
            }
            usage = {"input_tokens": 8, "output_tokens": 2, "total_tokens": 10}
            for event in (
                {"type": "response.created", "response": response},
                {"type": "response.output_item.done", "item": item},
                {"type": "response.completed", "response": {**response, "usage": usage}},
            ):
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())

    with _native_terminal(tmp_path, repository_root, Model, model="budget-check", route="responses") as term:
        term.write_user_text("/goal run 20 verify")
        term.send_key(PtyKey.ENTER)
        term.wait_for_screen_text("budgetLimited", timeout=20)
    screen = term.screen.snapshot().visible_text
    assert screen.count("budgetLimited") == 1
    assert "turn.failed" not in screen and "Conversation interrupted" not in screen
    assert "Token usage: total=20" in screen
    assert len(requests) == 2


@pytest.mark.anyio
async def test_background_confirmation_requires_pending_call_and_matching_process():
    terminals = AsyncMock()
    kernel = NativeKernel(Mock(), Mock(), terminals=terminals)
    sink = NativeOutput(Mock(), Mock(), Mock(), {}, {}, AsyncMock(), set())
    assert await kernel._background_commands(sink) == ()
    terminals.running.assert_not_awaited()
    sink.pending_commands.update({"same": "p1", "reused": "p2"})
    terminals.running.return_value = (
        KernelTerminal("same", "p1", "cmd", "/work"),
        KernelTerminal("different", "p2", "cmd", "/work"),
        KernelTerminal("reused", "p3", "cmd", "/work"),
    )
    assert await kernel._background_commands(sink) == ("same",)
    terminals.running.side_effect = RuntimeError("lost connection")
    assert await kernel._background_commands(sink) == ()


@requires_desktop_cli
@pytest.mark.pty_acceptance
def test_background_command_is_confirmed_in_place_and_can_be_stopped(tmp_path, repository_root):
    from tests.pty import PtyKey

    command = 'python -c "import time; time.sleep(45)"'
    calls = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body["model"])
            if len(calls) > 1:
                reply = {"role": "assistant", "content": "background-ready"}
            else:
                reply = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": "bg_test", "type": "function",
                    "function": {"name": "exec_command", "arguments": json.dumps({
                        "cmd": command, "yield_time_ms": 500,
                    })},
                }]}
            _send_chat_reply(self, body["model"], reply)

    with _native_terminal(tmp_path, repository_root, Model, model="chat-check", route="chat_completions") as term:
        term.write_user_text("start background process")
        term.send_key(PtyKey.ENTER)
        term.wait_for_screen_text("background-ready", timeout=20)
        screen = term.wait_for_screen_text("Started in background", timeout=10)
        assert "Result unconfirmed" not in screen.visible_text
        assert screen.visible_text.count("Started in background") == 1
        term.write_user_text("/ps")
        term.send_key(PtyKey.ENTER)
        term.wait_for_screen_text("[Kernel]", timeout=10)
        term.write_user_text("/stop")
        term.send_key(PtyKey.ENTER)
        term.wait_for_screen_text("Stopping all background terminals", timeout=10)
        term.write_user_text("/ps")
        term.send_key(PtyKey.ENTER)
        term.wait_for_screen_text("No background terminals running", timeout=10)
    assert len(calls) == 2


@requires_desktop_cli
@pytest.mark.pty_acceptance
def test_chat_continues_after_parallel_commands_with_private_reasoning(tmp_path, repository_root):
    from tests.pty import PtyKey

    requests = []
    marker = "private-replay-" + secrets.token_hex(12)

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body["messages"])
            if len(requests) == 1:
                reply = {
                    "role": "assistant", "reasoning_content": marker, "content": "Checking workspace.",
                    "tool_calls": [{
                        "index": i, "id": f"check_{i}", "type": "function",
                        "function": {"name": "exec_command", "arguments": json.dumps({"cmd": f"echo probe{i}"})},
                    } for i in range(2)],
                }
            else:
                reply = {"role": "assistant", "content": "checks-finished"}
            _send_chat_reply(self, body["model"], reply)

    with _native_terminal(tmp_path, repository_root, Model, model="chat-check", route="chat_completions") as term:
        term.write_user_text("check workspace")
        term.send_key(PtyKey.ENTER)
        screen = term.wait_for_screen_text("checks-finished", timeout=30)
    assert len(requests) == 2
    assistant, = (message for message in requests[1] if message["role"] == "assistant")
    assert assistant["content"] == "Checking workspace."
    assert assistant["reasoning_content"] == marker
    assert [call["id"] for call in assistant["tool_calls"]] == ["check_0", "check_1"]
    assert {m["tool_call_id"] for m in requests[1] if m["role"] == "tool"} == {"check_0", "check_1"}
    assert marker not in term.session.output_text()
    assert "• Running " not in screen.visible_text
    assert screen.visible_text.count("• Ran ") == 2
    transcript, = (tmp_path / "state" / "sessions").rglob("session-*.jsonl")
    assert marker not in transcript.read_text(encoding="utf-8")
    for rollout in (tmp_path / "kernel").rglob("rollout-*.jsonl"):
        assert marker not in rollout.read_text(encoding="utf-8")


@requires_desktop_cli
@pytest.mark.pty_acceptance
def test_chat_effort_changes_after_interrupting_patch_approval(tmp_path, repository_root):
    from tests.pty import PtyKey

    efforts = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            efforts.append(body.get("reasoning_effort"))
            if len(efforts) == 1:
                patch = "*** Begin Patch\n*** Add File: cancelled.txt\n+unexpected\n*** End Patch\n"
                reply = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": "pending", "type": "function",
                    "function": {"name": "apply_patch", "arguments": json.dumps({"patch": patch})},
                }]}
            else:
                reply = {"role": "assistant", "content": "next-turn-ok"}
            _send_chat_reply(self, body["model"], reply)

    with _native_terminal(tmp_path, repository_root, Model, model="chat-check", route="chat_completions") as term:
        term.write_user_text("propose a patch")
        term.send_key(PtyKey.ENTER)
        term.wait_for_screen_text("Yes, proceed", timeout=20)
        term.send_key(PtyKey.ESCAPE)
        interrupted = term.wait_for_screen_text("Conversation interrupted", timeout=20)
        term.write_user_text("/effort")
        term.send_key(PtyKey.ENTER)
        term.wait_for_screen_text("Update Reasoning Effort")
        term.write_user_text("2")
        term.wait_for_screen_text("chat-check medium")
        term.write_user_text("continue")
        term.send_key(PtyKey.ENTER)
        term.wait_for_screen_text("next-turn-ok", timeout=20)
    assert efforts == ["high", "medium"]
    assert "file_change · declined" in interrupted.visible_text
    assert "Result unconfirmed" not in interrupted.visible_text
    assert not (tmp_path / "workspace" / "cancelled.txt").exists()
    transcript, = (tmp_path / "state" / "sessions").rglob("session-*.jsonl")
    entries = [json.loads(line) for line in transcript.read_text(encoding="utf-8").splitlines()]
    assert [
        (entry["event"], entry["payload"].get("name"), entry["payload"].get("status"))
        for entry in entries if entry["event"] in {"tool.failed", "turn.interrupted", "turn.completed"}
    ] == [
        ("tool.failed", "file_change", "declined"),
        ("turn.interrupted", None, "interrupted"),
        ("turn.completed", None, "completed"),
    ]


async def _verify_goal(runtime, sessions, history, preferences, cwd, cid, sid, requests):
    kernel = NativeKernel(runtime, history, sessions=sessions)
    tasks = NativeTasks(sessions)
    context = SimpleNamespace(
        cwd=cwd, cid=cid, sid=sid, session_state=None, turn_id="goal-once",
        permissions=PermissionSettings("read-only", "never"),
    )
    execution = SimpleNamespace(
        context=context, message="/goal run 20 Test", system_message="", additional_context=(),
        input_payload={}, goal=GoalRun("Test", 20),
    )
    before = len(requests)
    for _ in range(2):
        host = HostCallbacks(context, preferences, None)
        sink = NativeOutput(
            SimpleNamespace(presentation=AsyncMock(), content=AsyncMock()), Mock(), Mock(),
            {}, {}, AsyncMock(), set(), host=host,
        )
        async with asyncio.timeout(20):
            result = await kernel._execute(execution, host, sink)
        assert result.status == "interrupted" and result.reason == "budgetLimited", result
        assert result.assistant_text == f"reply-{before + 2}"
        assert not sessions.active_threads and host.active_turn is None
        assert len(requests) == before + 2
    goal = await tasks.goal(cid, sid, "get")
    assert goal.status == "budgetLimited" and goal.tokens == goal.budget == 20
    assert (await tasks.timeline(cid, sid, 3))[-1].kind == "turnCompleted"
    assert await tasks.queued(cid, sid) == ()
    assert await tasks.goal(cid, sid, "clear") is None
    assert await tasks.goal(cid, sid, "get") is None
    with pytest.raises(ValueError, match="没有内核线程"):
        await tasks.queued(cid, "another")

    context.turn_id = "goal-interrupt"
    execution.goal = GoalRun("Test interrupt", 2000)
    host = HostCallbacks(context, preferences, None)
    sink = NativeOutput(
        SimpleNamespace(presentation=AsyncMock(), content=AsyncMock()), Mock(), Mock(),
        {}, {}, AsyncMock(), set(), host=host,
    )
    async with asyncio.timeout(20):
        operation = asyncio.create_task(kernel._execute(execution, host, sink))
        while host.active_turn is None and not operation.done():
            await asyncio.sleep(0.001)
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
    assert sink.submission_result.status == "interrupted"
    assert sink.submission_result.reason == "paused"
    assert sink.submission_result.response_id
    assert host.active_turn is None and not sessions.active_threads
    assert (await tasks.goal(cid, sid, "get")).status == "paused"
    assert await tasks.goal(cid, sid, "clear") is None


async def _verify_connection_lifecycle(runtime, sessions, history, preferences, cwd, cid, sid):
    kernel = NativeKernel(runtime, history, sessions=sessions)

    async def execute(key, policy, *, reviewer="user", network="restricted", mode="read-only"):
        context = SimpleNamespace(
            cwd=cwd, cid=cid, sid=sid, session_state=None, turn_id=key,
            permissions=PermissionSettings(mode, policy, approvals_reviewer=reviewer, network_access=network),
        )
        host = HostCallbacks(context, preferences, None)
        sink = NativeOutput(
            SimpleNamespace(presentation=AsyncMock(), content=AsyncMock()), Mock(), Mock(),
            {}, {}, AsyncMock(), set(), host=host,
        )
        execution = SimpleNamespace(
            context=context, message=key, system_message="", additional_context=(), input_payload={}, goal=None,
        )
        result = await kernel._execute(execution, host, sink)
        assert result.ok, result.error
        connection = sessions.connections[cid, sid]
        assert connection.host is None
        return connection

    first = await execute("reuse-1", "never")
    second = await execute("reuse-2", "never")
    assert first is second
    preferences["primary"].update(reasoning_effort="high")
    hot = await execute("hot-settings", "never")
    assert hot is second
    assert (await hot.client.thread_read(hot.tid)).thread.reasoning_effort.root == "high"
    # Capabilities are keyed by model in the server's startup configuration.
    preferences["primary"].update(model="local-test-2")
    updated = await execute("changed-model", "never")
    assert updated is not hot and updated.tid == hot.tid
    current = (await updated.client.thread_read(updated.tid)).thread
    assert current.model == "local-test-2" and current.reasoning_effort.root == "high"
    preferences["primary"] = {**preferences["primary"], "model": "local-test", "reasoning_effort": "low"}
    changed = await execute("changed", "on-request")
    assert changed is not updated and changed.tid == updated.tid
    current = (await changed.client.thread_read(changed.tid)).thread
    assert current.model == "local-test" and current.reasoning_effort.root == "low"
    preferences["primary"].update(model="local-test-3", model_context_window=500000, reasoning_effort="medium")
    resized = await execute("changed-window", "on-request")
    assert resized is not changed and resized.tid == changed.tid
    current = (await resized.client.thread_read(resized.tid)).thread
    assert current.model == "local-test-3" and current.reasoning_effort.root == "medium"
    await resized.client.close()
    recovered = await execute("recovered", "on-request")
    assert recovered is not resized and recovered.tid == resized.tid
    current = (await recovered.client.thread_read(recovered.tid)).thread
    assert current.model == "local-test-3" and current.reasoning_effort.root == "medium"
    reviewer = await execute("reviewer", "on-request", reviewer="auto_review")
    assert reviewer is not recovered and reviewer.tid == recovered.tid
    online = await execute("network", "on-request", reviewer="auto_review", network="enabled")
    assert online is not reviewer and online.tid == reviewer.tid
    writable = await execute("workspace", "on-request", mode="workspace-write", network="enabled")
    assert writable.settings["network"] and writable.tid == online.tid
    assert writable.notifications is not None and not writable.notifications.done()


@pytest.mark.anyio
async def test_replacing_connection_reserves_session_until_shutdown(tmp_path):
    runtime = NativeRuntime(tmp_path / "runtime", tmp_path)
    sessions = NativeSessions(runtime, Mock(), str, Mock(), str)
    ctx = SimpleNamespace(cwd=str(tmp_path), cid="cid", sid="sid", permissions=PermissionSettings("read-only", "never"))
    scope = (ctx.cid, ctx.sid)
    old = NativeConnection(Mock(), {})
    sessions.connections[scope] = old

    def borrow():
        host = HostCallbacks(ctx, {}, None)
        return connect_thread(runtime, sessions, host, Mock(), {}, {}, sessions.history, review=False)

    async def on_close():
        assert sessions.connections[scope] is not old
        with pytest.raises(RuntimeError, match="活动轮次"):
            async with borrow():
                pytest.fail("shared a connection during shutdown")
        await sessions.close_session(*scope)

    old.resources.push_async_callback(on_close)
    with patch.object(NativeConnection, "open", new_callable=AsyncMock) as start:
        with pytest.raises(RuntimeError, match="会话已关闭"):
            async with borrow():
                pytest.fail("reopened a closed session")
        start.assert_not_awaited()
    assert not sessions.connections


@pytest.mark.anyio
async def test_idle_and_late_callbacks_never_reach_the_next_turn():
    host = SimpleNamespace(active_turn=("thread", "new"), answer=AsyncMock(return_value={"decision": "accept"}))
    connection = NativeConnection(Mock(), {})
    params = {"threadId": "thread", "turnId": "old"}
    with pytest.raises(RuntimeError):
        await connection.answer("item/commandExecution/requestApproval", params)
    connection.host = host
    with pytest.raises(RuntimeError):
        await connection.answer("item/commandExecution/requestApproval", params)
    host.answer.assert_not_awaited()
    params["turnId"] = "new"
    assert await connection.answer("item/commandExecution/requestApproval", params) == {"decision": "accept"}
