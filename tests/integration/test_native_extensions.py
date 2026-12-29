# -*- coding: utf-8 -*-

import asyncio
import json
import sys
import threading
from contextlib import nullcontext
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import (
    parse_qs,
    urlencode,
    urlsplit,
)
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from agent.adapters.protocol.native import (
    NativeKernel,
    NativeOutput,
)
from agent.adapters.protocol.native_callbacks import HostCallbacks
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_extensions import (
    hook_config,
    mcp_config,
    project_server_status,
    project_servers,
    verify_hooks,
    with_mcp_environment,
)
from agent.adapters.protocol.native_login import NativeMcpLogin
from agent.adapters.protocol.native_sessions import NativeSessions
from agent.application.config.settings import FeatureSettings
from agent.domain.hooks import HOOK_EVENT_NAMES
from agent.domain.mcp_oauth import (
    McpOAuthLoginRequest,
    McpOAuthTarget,
)
from agent.domain.policies import PermissionSettings
from agent.harness.mcp.owner import McpRuntimeOwner
from agent.ports.mcp_runtime import (
    McpControlRequest,
    McpSingleService,
)
from infrastructure.hooks.discovery import resolve_hook_definitions
from tests.external_mcp.fixtures import (
    FixtureSpec,
    read_facts,
    remote_fixture,
)


@pytest.mark.anyio
async def test_menu_controls_only_next_turn_and_rejects_stale_workspace(tmp_path):
    servers = {"docs": {"command": "runner", "enabled": False, "enabled_tools": []}}
    menu = McpRuntimeOwner(SimpleNamespace(workspace=tmp_path, load=lambda: {"mcp_servers": servers}))
    first = menu.snapshot
    request = McpControlRequest(first.runtime_id, first.workspace, "force", McpSingleService("docs"))
    await menu.control(request)
    assert menu.snapshot.services[0].state == "pending"
    config = mcp_config(servers, menu.selections(servers))
    assert config["mcp_servers"]["docs"] == {"command": "runner", "enabled": True, "enabled_tools": []}
    assert not servers["docs"]["enabled"]
    await menu.control(McpControlRequest(first.runtime_id, first.workspace, "restart", request.target))
    assert menu.snapshot.services[0].state == "stopped"
    assert menu.connection_revision == first.runtime_id
    await menu.control(request)
    servers["docs"]["command"] = "different"
    assert not menu.selections(servers)
    assert menu.snapshot.services[0].state == "stopped"
    menu.reset()
    with pytest.raises(RuntimeError):
        await menu.control(request)


@pytest.mark.anyio
async def test_mcp_startup_status_is_scoped_and_restart_expires_on_workspace_switch(tmp_path):
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    servers = {"docs": {"url": "https://example.test/mcp"}}
    config = SimpleNamespace(workspace=tmp_path, load=lambda: {"mcp_servers": servers})
    menu = McpRuntimeOwner(config)
    first = menu.snapshot
    for thread, environment in [("other", None), ("current", "env")]:
        event = api.McpServerStatusUpdatedNotification(
            thread_id=thread, environment_id=environment, status="ready", name="docs",
        )
        project_server_status(event, menu, "current")
    assert menu.snapshot.services[0].state == "pending"
    for status, state in [("starting", "starting"), ("ready", "ready"), ("failed", "failed"), ("cancelled", "stopped")]:
        event = api.McpServerStatusUpdatedNotification(
            thread_id="current", status=status, name="docs", error="private",
        )
        project_server_status(event, menu, "current")
        service = menu.snapshot.services[0]
        assert (service.state, service.transport) == (state, "streamable_http")
        assert service.connection_error is None
    request = McpControlRequest(first.runtime_id, first.workspace, "restart", McpSingleService("docs"))
    await menu.control(request)
    assert menu.connection_revision != first.runtime_id and menu.snapshot.services[0].state == "pending"
    previous = menu.connection_revision
    config.workspace = tmp_path / "new"
    menu.reset()
    assert menu.connection_revision not in {previous, first.runtime_id} and not menu.selections(servers)
    with pytest.raises(RuntimeError, match="workspace"):
        await menu.control(request)


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["reset", "restart"])
async def test_pending_mcp_snapshot_cannot_overwrite_newer_connection(tmp_path, change):
    pytest.importorskip("agent_runtime")
    servers = {"docs": {"command": "runner"}}
    menu = McpRuntimeOwner(SimpleNamespace(workspace=tmp_path, load=lambda: {"mcp_servers": servers}))
    first = menu.snapshot

    async def delayed(*args, **kwargs):
        if change == "reset":
            menu.reset()
        else:
            await menu.control(McpControlRequest(first.runtime_id, first.workspace, "restart", McpSingleService("docs")))
        menu.observe_startup("docs", "starting")
        return SimpleNamespace(data=[], next_cursor=None)

    await project_servers(Mock(request=AsyncMock(side_effect=delayed)), "thread", menu)
    assert menu.snapshot.services[0].state == "starting"


@pytest.mark.anyio
@pytest.mark.parametrize("last_cursor", [None, "first"])
async def test_mcp_snapshot_requires_complete_pages_without_cursor_cycles(last_cursor):
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    menu = Mock(connection_revision="active")
    service = {
        "name": "docs", "runtimeStatus": "connected", "authStatus": "unsupported",
        "resources": [], "resourceTemplates": [], "tools": {},
    }
    client = AsyncMock()
    client.request.side_effect = [
        api.ListMcpServerStatusResponse(data=[service], nextCursor="first"),
        api.ListMcpServerStatusResponse(data=[], nextCursor="second"),
        api.ListMcpServerStatusResponse(data=[], nextCursor=last_cursor),
    ]
    await project_servers(client, "thread", menu)
    params = {"threadId": "thread", "detail": "toolsAndAuthOnly"}
    assert [call.args[1] for call in client.request.await_args_list] == [
        params, {**params, "cursor": "first"}, {**params, "cursor": "second"},
    ]
    if last_cursor:
        menu.observe.assert_not_called()
    else:
        menu.observe.assert_called_once()
        assert menu.observe.call_args.args[0]["docs"].state == "ready"


def test_disabled_mcp_does_not_validate_unused_oauth_parameters():
    servers = {"docs": {
        "url": "https://example.test/mcp", "enabled": False,
        "oauth": {"client_metadata_url": "https://example.test/meta"},
    }}
    assert mcp_config(servers, {})["mcp_servers"]["docs"] == {
        "url": "https://example.test/mcp", "enabled": False,
    }
    with pytest.raises(ValueError, match="OAuth"):
        mcp_config(servers, {"docs": True})
    assert servers["docs"]["enabled"] is False


@pytest.mark.anyio
async def test_kernel_rechecks_skill_allowlist_and_restarts_mcp_without_losing_thread(tmp_path, repository_root):
    pytest.importorskip("agent_runtime")
    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if binary is None or not binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    cwd = tmp_path / "workspace"

    def add_skill(name):
        folder = cwd / ".agents" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Local skill {name}\n---\nExample.\n", encoding="utf-8",
        )

    add_skill("visible-skill")
    add_skill("hidden-skill")
    bundled = tmp_path / "bundled"
    duplicate = bundled / "visible-skill"
    duplicate.mkdir(parents=True)
    (duplicate / "SKILL.md").write_text(
        "---\nname: visible-skill\ndescription: Built-in.\n---\nBUNDLED_BODY_MARKER\n", encoding="utf-8",
    )
    with (cwd / ".agents" / "skills" / "visible-skill" / "SKILL.md").open("a", encoding="utf-8") as skill:
        skill.write("PROJECT_BODY_MARKER\n")
    fixture = FixtureSpec(tmp_path, "sample", repository=repository_root)
    servers = {"sample": {
        "enabled": True, "required": True, "command": sys.executable,
        "args": list(fixture.arguments()), "cwd": str(repository_root),
    }}
    menu = McpRuntimeOwner(SimpleNamespace(workspace=cwd, load=lambda: {"mcp_servers": servers}))
    runtime = NativeRuntime(
        binary, tmp_path / "kernel", bundled_skills=bundled, skill_settings=lambda: {"enabled": ["visible-skill"]},
        extension_settings=lambda _: ((), servers), mcp_menu=lambda: menu,
    )
    history = Mock()
    history.read_transcript.return_value = []
    sessions = NativeSessions(runtime, history, lambda: str(cwd), Mock(), str)
    kernel = NativeKernel(runtime, history, sessions=sessions)
    prompts = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            prompts.append(self.rfile.read(int(self.headers["Content-Length"])).decode())
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            response = {"id": f"resp_{len(prompts)}"}
            item = {
                "type": "message", "id": f"msg_{len(prompts)}", "role": "assistant",
                "content": [{"type": "output_text", "text": "done"}],
            }
            for event in (
                {"type": "response.created", "response": response},
                {"type": "response.output_item.done", "item": item},
                {"type": "response.completed", "response": response},
            ):
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())

    async def execute(key, message=None):
        context = SimpleNamespace(
            cwd=str(cwd), cid="client", sid="session", session_state=None, turn_id=key,
            permissions=PermissionSettings("read-only", "never"),
        )
        host = HostCallbacks(context, {}, {"primary": {
            "enabled": True, "base_url": f"http://127.0.0.1:{model.server_port}/v1",
            "model": "test", "route": "responses",
        }}, None)
        sink = NativeOutput(
            SimpleNamespace(presentation=AsyncMock(), content=AsyncMock()), Mock(), Mock(),
            {}, {}, AsyncMock(), set(), host=host,
        )
        execution = SimpleNamespace(
            context=context, message=message or key, system_message="", additional_context=(), input_payload={}, goal=None,
        )
        result = await kernel._execute(execution, host, sink)
        assert result.ok, result.error
        return sessions.connections["client", "session"]

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        worker = threading.Thread(target=model.serve_forever, daemon=True)
        worker.start()
        try:
            async with asyncio.timeout(60):
                first = await execute("initial", "$visible-skill please")
                assert "visible-skill" in prompts[0]
                assert "PROJECT_BODY_MARKER" in prompts[0] and "BUNDLED_BODY_MARKER" not in prompts[0]
                assert await execute("same") is first
                add_skill("unexpected-skill")
                filtered = await execute("new-file")
                assert filtered is not first and filtered.tid == first.tid
                snapshot = menu.snapshot
                await menu.control(McpControlRequest(
                    snapshot.runtime_id, snapshot.workspace, "restart", McpSingleService("sample"),
                ))
                restarted = await execute("restart")
                assert restarted is not filtered and restarted.tid == first.tid
                assert await execute("reuse") is restarted
        finally:
            await sessions.close()
            model.shutdown()
            worker.join()
    assert all("hidden-skill" not in prompt and "unexpected-skill" not in prompt for prompt in prompts)
    started = [fact.pid for fact in read_facts(fixture.facts_path) if fact.event == "process.started"]
    assert len(started) == len(set(started)) == 3


@pytest.mark.anyio
async def test_kernel_confirms_all_reviewed_hook_events(tmp_path, repository_root):
    sdk = pytest.importorskip("agent_runtime")
    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if binary is None or not binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    runtime = NativeRuntime(binary, tmp_path / "kernel")
    hooks = {event: [{"hooks": [{"type": "command", "command": "echo hook"}]}] for event in HOOK_EVENT_NAMES}
    hooks["SubagentStart"] = [{"matcher": "worker", "hooks": [
        {"type": "command", "command": "echo worker", "additionalContextLimit": 100},
        {"type": "mcp_tool", "server": "docs", "tool": "ping", "input": {}, "additionalContextLimit": 200},
    ]}]
    extensions = hook_config(resolve_hook_definitions(hooks, source_scope="user", source_path=tmp_path / "config.toml"))
    assert len(extensions["hooks"]["state"]) == len(HOOK_EVENT_NAMES) + 1
    assert [item["hooks"][0]["additionalContextLimit"] for item in extensions["hooks"]["SubagentStart"]] == [100, 200]
    with sdk.ReceiptStore() as store:
        config = await runtime.configure(str(tmp_path), {"primary": {
            "enabled": True, "base_url": "http://127.0.0.1:9/v1", "model": "test", "route": "responses",
        }}, store)
        async with sdk.AsyncAgentRuntimeClient(config, approval_handler=AsyncMock()) as client:
            await client.initialize()
            thread = await client.thread_start({"cwd": str(tmp_path), "config": extensions})
            await verify_hooks(client, thread.thread.id, extensions)


@pytest.mark.anyio
async def test_native_subagent_hooks_and_verified_final_reply(tmp_path, repository_root):
    pytest.importorskip("agent_runtime")
    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if binary is None or not binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    events = ("PreModelRequest", "PostModelRequest", "SubagentStart", "SubagentStop")
    definitions = resolve_hook_definitions({
        event: [{"hooks": [{"type": "command", "command": f"echo {event} >> events.txt"}]}]
        for event in events
    }, source_scope="user", source_path=tmp_path / "config.toml")
    runtime = NativeRuntime(binary, tmp_path / "kernel", extension_settings=lambda _: (definitions, {}))
    history = Mock()
    history.read_transcript.return_value = []
    sessions = NativeSessions(runtime, history, lambda: str(tmp_path), Mock(), str)
    kernel = NativeKernel(runtime, history, sessions=sessions, features=FeatureSettings(subagents=True))
    replies = []
    complete = threading.Event()

    def record(event, *, actor, payload):
        if event == "tool.completed" and payload["name"] == "agent_completed":
            replies.extend(payload["result"]["data"]["agents"].values())
            complete.set()

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            last = body["input"][-1]
            child = last.get("recipient") == "/root/audit"
            if last.get("role") == "user":
                items = [{
                    "type": "function_call", "namespace": "collaboration", "name": "spawn_agent",
                    "call_id": "call_spawn", "arguments": json.dumps({
                        "task_name": "audit", "message": "Child task", "fork_turns": "none",
                    }),
                }]
            else:
                if last.get("call_id") == "call_spawn":
                    complete.wait(5)
                label = "child" if child else "parent"
                items = [{
                    "type": "message", "role": "assistant", "phase": phase, "id": f"{label}_{phase}",
                    "content": [{"type": "output_text", "text": f"{label}-{phase}"}],
                } for phase in ("commentary", "final_answer")]
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for event in [
                {"type": "response.created", "response": {"id": "response"}},
                *({"type": "response.output_item.done", "item": item} for item in items),
                {"type": "response.completed", "response": {"id": "response"}},
            ]:
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        worker = threading.Thread(target=model.serve_forever, daemon=True)
        worker.start()
        try:
            context = SimpleNamespace(
                cid="client", sid="session", turn_id="test", session_state=None, cwd=str(tmp_path),
                permissions=PermissionSettings("read-only", "never"),
            )
            host = HostCallbacks(context, {}, {"primary": {
                "enabled": True, "base_url": f"http://127.0.0.1:{model.server_port}/v1",
                "model": "local-test", "route": "responses",
            }}, None)
            sink = NativeOutput(AsyncMock(), SimpleNamespace(append=record), Mock(), {}, {}, AsyncMock(), set(), host=host)
            async with asyncio.timeout(20):
                result = await kernel._execute(SimpleNamespace(
                    context=context, message="spawn", system_message="", additional_context=(), input_payload={}, goal=None,
                ), host, sink)
            assert result.ok and result.assistant_text == "parent-final_answer", result
        finally:
            complete.set()
            await sessions.close()
            model.shutdown()
            worker.join()
    calls = [line.strip() for line in (tmp_path / "events.txt").read_text().splitlines()]
    assert calls.count("PreModelRequest") == calls.count("PostModelRequest") >= 3
    assert [event for event in calls if event.startswith("Subagent")] == ["SubagentStart", "SubagentStop"]
    assert replies == [{"status": "completed", "path": "/root/audit", "message": "child-final_answer"}]


@pytest.mark.anyio
async def test_missing_hook_confirmation_aborts_before_user_input(tmp_path):
    pytest.importorskip("agent_runtime")
    definitions = resolve_hook_definitions(
        {"PreToolUse": [{"matcher": "exec_command", "hooks": [{"type": "command", "command": "echo checked"}]}]},
        source_scope="user", source_path=tmp_path / "config.toml",
    )
    config = hook_config(definitions)
    client = Mock(request=AsyncMock(return_value=SimpleNamespace(data=[])))
    with pytest.raises(RuntimeError, match="未确认"):
        await verify_hooks(client, "thread", config)
    assert client.request.await_args.args == ("hooks/list", {"threadId": "thread"})


def test_server_environment_is_explicit_and_missing_credentials_do_not_fall_back(tmp_path):
    sdk = pytest.importorskip("agent_runtime")
    with sdk.ReceiptStore() as store:
        config = sdk.AgentRuntimeConfig(server_bin=sys.executable, home=str(tmp_path), receipts=store)
        server = {"url": "https://example.test/mcp", "bearer_token_env_var": "UNSET_MCP_EXAMPLE_410"}
        with pytest.raises(ValueError, match="认证环境变量"):
            with_mcp_environment(config, mcp_config({"docs": server}, {}))
        isolated = with_mcp_environment(config, mcp_config({"docs": server}, {"docs": False}))
        assert "UNSET_MCP_EXAMPLE_410" not in str(isolated.config_overrides)


@pytest.mark.anyio
@pytest.mark.parametrize("policy", ["approve", "accept", "decline", "cancel", "hook", "http"])
@pytest.mark.parametrize("route", ["responses", "chat_completions", "messages"])
async def test_native_hook_and_mcp_with_local_model(tmp_path, repository_root, policy, route):
    sdk = pytest.importorskip("agent_runtime")
    runtime = NativeRuntime.discover(repository_root, tmp_path)
    if runtime.binary is None or not runtime.binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    transport = "streamable_http" if policy == "http" else "stdio"
    fixture = FixtureSpec(tmp_path, "sample", transport, repository=repository_root)
    async with remote_fixture(fixture) if policy == "http" else nullcontext() as remote:
        transport_config = {"url": remote.url} if remote else {
            "command": sys.executable, "args": list(fixture.arguments()), "cwd": str(repository_root),
        }
        await _run_native_extension_case(sdk, runtime, tmp_path, fixture, transport_config, policy, route)


def _compatible_events(route, call):
    name = "mcp__sample__ping"
    arguments = json.dumps({"value": "proof-82"})
    if route == "chat_completions":
        delta = {"tool_calls": [{
            "index": 0, "id": "call1", "type": "function", "function": {"name": name, "arguments": arguments},
        }]} if call else {"role": "assistant", "content": "done"}
        yield {"id": "local", "choices": [{"index": 0, "delta": delta}]}
        yield {"id": "local", "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if call else "stop"}]}
        return
    yield {"type": "message_start", "message": {"id": "local", "role": "assistant"}}
    yield {"type": "content_block_start", "index": 0, "content_block": (
        {"type": "tool_use", "name": name, "id": "call1", "input": {}} if call else {"type": "text", "text": ""}
    )}
    yield {"type": "content_block_delta", "index": 0, "delta": (
        {"type": "input_json_delta", "partial_json": arguments} if call else {"type": "text_delta", "text": "done"}
    )}
    yield {"type": "content_block_stop", "index": 0}
    yield {"type": "message_delta", "delta": {"stop_reason": "tool_use" if call else "end_turn"}}
    yield {"type": "message_stop"}


async def _run_native_extension_case(sdk, runtime, tmp_path, fixture, transport_config, policy, route):
    servers = {"sample": {
        **transport_config,
        "required": True, "enabled_tools": ["ping"],
        "default_tools_approval_mode": "prompt" if policy in {"accept", "decline", "cancel"} else "approve",
    }}
    menu = McpRuntimeOwner(SimpleNamespace(workspace=tmp_path, load=lambda: {"mcp_servers": servers}))
    handlers = [{"type": "command", "command": "echo accepted >> calls.txt"}]
    if policy == "hook":
        handlers.append({"type": "mcp_tool", "server": "sample", "tool": "ping", "input": {"value": "hook"}})
    definitions = resolve_hook_definitions({
        "UserPromptSubmit": [{"hooks": handlers}],
    }, source_scope="user", source_path=tmp_path / "config.toml")
    runtime = NativeRuntime(
        runtime.binary, tmp_path / "kernel", extension_settings=lambda _: (definitions, servers), mcp_menu=lambda: menu,
    )
    assert "mcp_servers" not in runtime.extensions(str(tmp_path), include_mcp=False)
    observed = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            observed.append(body)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if route != "responses":
                for event in _compatible_events(route, len(observed) == 1 and policy != "hook"):
                    if route == "messages":
                        self.wfile.write(f"event: {event['type']}\n".encode())
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                if route == "chat_completions":
                    self.wfile.write(b"data: [DONE]\n\n")
                return
            item = {
                "type": "function_call", "call_id": "call1", "name": "ping",
                "namespace": "mcp__sample", "arguments": json.dumps({"value": "proof-82"}),
            } if len(observed) == 1 and policy != "hook" else {
                "type": "message", "id": "msg", "role": "assistant",
                "content": [{"type": "output_text", "text": "done"}],
            }
            response_id = f"resp_{len(observed)}"
            for event in (
                {"type": "response.created", "response": {"id": response_id}},
                {"type": "response.output_item.done", "item": item},
                {"type": "response.completed", "response": {"id": response_id}},
            ):
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model, sdk.ReceiptStore() as store:
        worker = threading.Thread(target=model.serve_forever, daemon=True)
        worker.start()
        try:
            cwd = str(tmp_path)
            config = await runtime.configure(cwd, {"primary": {
                "enabled": True, "base_url": f"http://127.0.0.1:{model.server_port}/v1",
                "model": "test", "route": route,
            }}, store)
            extensions = runtime.extensions(cwd)
            assert "calls.txt" not in str(config.config_overrides)
            ask = AsyncMock(return_value=SimpleNamespace(decision=policy, source="user", reason="user"))
            context = SimpleNamespace(
                sid="host-session", turn_id="host-turn", permissions=PermissionSettings("read-only", "on-request"),
                approval_coordinator=SimpleNamespace(request_outcome=ask),
            )
            host = HostCallbacks(context, {}, {}, None)
            callback = AsyncMock(side_effect=host.answer)
            async with asyncio.timeout(40), sdk.AsyncAgentRuntimeClient(config, approval_handler=callback) as client:
                await client.initialize()
                thread = await client.thread_start({"cwd": cwd, "config": extensions, "sandbox": "read-only"})
                tid = thread.thread.id
                await verify_hooks(client, tid, extensions)
                turn = await client.turn_start(tid, "call ping")
                host.active_turn = (tid, turn.turn.id)
                await client.wait_for_turn_completed(turn.turn.id)
                await project_servers(client, tid, menu)
        finally:
            model.shutdown()
            worker.join()
    assert (tmp_path / "calls.txt").read_text().splitlines() == ["accepted"]
    assert menu.snapshot.services[0].tools == ("ping",)
    if route == "responses":
        namespaces = [tool for tool in observed[0]["tools"] if tool.get("name") == "mcp__sample"]
        assert len(namespaces) == 1, str([t.get("name") for t in observed[0]["tools"]])
        assert [tool["name"] for tool in namespaces[0]["tools"]] == ["ping"]
    else:
        names = [tool.get("function", tool)["name"] for tool in observed[0]["tools"]]
        assert [name for name in names if name.startswith("mcp__")] == ["mcp__sample__ping"]
        if policy != "hook":
            replay = str(observed[1]["messages"])
            assert "mcp__sample__ping" in replay and replay.count("call1") == 2
    assert len(observed) == (1 if policy == "hook" else 2)
    calls = sum(fact.event == "tool.started" for fact in read_facts(fixture.facts_path))
    assert calls == int(policy not in {"cancel", "decline"})
    if policy in {"approve", "accept", "http"}:
        assert "proof-82" in str(observed[1].get("input") or observed[1]["messages"])
    if policy in {"decline", "cancel"}:
        expected = "user cancelled MCP tool call" if policy == "cancel" else "user rejected MCP tool call"
        assert expected in str(observed[1].get("input") or observed[1]["messages"])
    if policy in {"approve", "hook", "http"}:
        callback.assert_not_called()
    else:
        ask.assert_awaited_once()
        assert ask.await_args.args[0]["tool_name"] == "ping"
        callback.assert_awaited_once()
        method, params = callback.await_args.args
        assert method == "mcpServer/elicitation/request"
        assert params["_meta"]["agent_runtime_approval_kind"] == "mcp_tool_call"
        assert params["threadId"] == tid and params["turnId"] == turn.turn.id


@pytest.mark.anyio
async def test_oauth_login_correlates_completion_and_keeps_headers_out_of_arguments(tmp_path):
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    runtime = NativeRuntime(Path(sys.executable), tmp_path / "kernel")
    presenter = Mock()
    login = NativeMcpLogin(runtime, tmp_path, AsyncMock(return_value=False))
    request = McpOAuthLoginRequest(
        McpOAuthTarget("docs", "https://example.test/mcp"), headers=(("X-Key", "private-header"),),
    )
    with patch("agent_runtime.AsyncAgentRuntimeClient") as sdk:
        client = sdk.return_value.__aenter__.return_value
        client.initialize = AsyncMock()
        client.request = AsyncMock(return_value=SimpleNamespace(
            login_id="current", authorization_url="https://example.test/authorize",
        ))
        client.next_notification = AsyncMock(side_effect=[
            SimpleNamespace(payload=api.McpServerOauthLoginCompletedNotification(
                name="docs", success=success, login_id=identity,
            )) for identity, success in [("old", False), ("current", True)]
        ])
        await login.login(request, presenter)
        config = sdk.call_args.args[0]
        assert "private-header" not in str(config.config_overrides)
        assert "private-header" in config.env.values()
        assert client.request.await_args.args[0] == "mcpServer/oauth/login"
        assert client.next_notification.await_count == 2
        presenter.browser_unavailable.assert_called_once()


@pytest.mark.anyio
async def test_manual_login_and_logout_use_native_credential_store(tmp_path, repository_root):
    pytest.importorskip("agent_runtime")
    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if binary is None or not binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    home = tmp_path / "kernel"
    home.mkdir()
    (home / "config.toml").write_text('mcp_oauth_credentials_store = "file"\n', encoding="utf-8")
    exchanges = []

    class Provider(BaseHTTPRequestHandler):
        def reply(self, data):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            if self.path == "/.well-known/oauth-authorization-server/mcp":
                self.reply({
                    "issuer": base + "/mcp", "authorization_endpoint": base + "/authorize",
                    "token_endpoint": base + "/token", "registration_endpoint": base + "/register",
                    "token_endpoint_auth_methods_supported": ["none"], "response_types_supported": ["code"],
                    "code_challenge_methods_supported": ["S256"],
                })
            else:
                self.send_error(404)

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.path == "/register":
                self.reply({**json.loads(body), "client_id": "local-client"})
            elif self.path == "/token":
                exchanges.append(parse_qs(body.decode())["code"])
                self.reply({"access_token": "local-token", "token_type": "Bearer", "expires_in": 3600})
            else:
                self.send_error(404)

    presenter = Mock()

    async def paste():
        params = parse_qs(urlsplit(presenter.authorization_url.call_args.args[0]).query)
        return params["redirect_uri"][0] + "?" + urlencode({"state": params["state"][0], "code": "test-only"})

    presenter.read_callback = AsyncMock(side_effect=paste)
    browser = AsyncMock()
    login = NativeMcpLogin(NativeRuntime(binary, home), tmp_path, browser)
    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as provider:
        base = f"http://127.0.0.1:{provider.server_port}"
        target = McpOAuthTarget("docs", base + "/mcp")
        worker = threading.Thread(target=provider.serve_forever, daemon=True)
        worker.start()
        try:
            await login.login(McpOAuthLoginRequest(target, scopes=(), timeout_sec=25), presenter, manual=True)
            assert exchanges == [["test-only"]]
            browser.assert_not_called()
            assert await login.logout(target)
            assert not await login.logout(target)
        finally:
            provider.shutdown()
            worker.join()


@pytest.mark.anyio
async def test_manual_login_stops_reader_when_browser_wins(tmp_path):
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    reader_started = asyncio.Event()
    stopped = asyncio.Event()

    async def read_callback():
        reader_started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    async def next_notification():
        await reader_started.wait()
        return SimpleNamespace(payload=api.McpServerOauthLoginCompletedNotification(
            name="docs", success=True, login_id="current",
        ))

    client = SimpleNamespace(next_notification=next_notification, request=AsyncMock())
    login = NativeMcpLogin(NativeRuntime(Path(sys.executable), tmp_path), tmp_path, AsyncMock())
    await asyncio.wait_for(login._manual(client, "docs", "current", SimpleNamespace(read_callback=read_callback)), 3)
    assert stopped.is_set()
    client.request.assert_not_called()
