# -*- coding: utf-8 -*-

import asyncio
import json
import os
import sys
import threading
from contextlib import asynccontextmanager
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

import composition

from agent.adapters.protocol.native import (
    NativeKernel,
    NativeOutput,
)
from agent.adapters.protocol.native_callbacks import HostCallbacks
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_extensions import with_mcp_environment
from agent.adapters.protocol.native_sessions import NativeSessions
from agent.domain.policies import PermissionSettings
from agent.harness.execution.resources import ExecutionResources
from infrastructure.errors import AppError
from infrastructure.services.runtime_context import ServiceRuntimeSpec
from infrastructure.services.server_manager import ServerManage
from infrastructure.services.tool_credentials import (
    issue_tool_token,
    signing_key,
)
from protocol.eidos.client import EidosConfig
from protocol.transport import config
from tests.external_mcp.fixtures import close_fixture_process


def test_local_service_only_binds_a_scoped_child_environment():
    local = EidosConfig(env={"PATH": "local"})
    extensions = {"mcp_servers": {"docs": {"command": "docs"}, "cua_repl": {"command": "sky"}}}
    assert with_mcp_environment(local, extensions) == local
    assert "helix" not in extensions["mcp_servers"]
    bound = with_mcp_environment(local, extensions, service_token="test-secret")
    assert bound.env == {"PATH": "local", "HELIX_MCP_TOKEN": "test-secret"}
    assert local.env == {"PATH": "local"}
    servers = extensions["mcp_servers"]
    assert set(servers) == {"helix", "docs", "cua_repl"}
    assert servers["helix"]["url"] == "http://127.0.0.1:3333/tools/mcp"
    assert servers["helix"]["required"]
    assert servers["helix"]["bearer_token_env_var"] == "HELIX_MCP_TOKEN"
    assert "test-secret" not in repr((bound, extensions))
    with pytest.raises(ValueError):
        with_mcp_environment(
            EidosConfig(server_url="wss://example.org/v1/eidos/ws", token_provider=AsyncMock()), {},
            service_token="test-secret",
        )


@pytest.mark.parametrize("external", [
    {"helix": {"url": "http://example.org"}},
    {"Helix": {"command": "other"}},
    {"other": {"bearer_token_env_var": "HELIX_MCP_TOKEN"}},
    {"other": {"env_http_headers": {"X-Auth": "helix_mcp_token"}}},
    {"other": {"env_vars": ["HELIX_MCP_TOKEN"]}},
])
def test_local_service_rejects_ambiguous_routing_and_shared_credentials(external):
    with pytest.raises(ValueError):
        with_mcp_environment(EidosConfig(env={}), {"mcp_servers": external}, service_token="test-secret")


@pytest.mark.anyio
async def test_recheck_service_before_reusing_cached_grant():
    issue = Mock(return_value="grant")
    app = composition.ApplicationHost.__new__(composition.ApplicationHost)
    app.execution = ExecutionResources(issue_token=issue)
    verify = AsyncMock(side_effect=["instance", None, AppError("Untrusted service"), "instance"])
    app.service_runtime = SimpleNamespace(manager=SimpleNamespace(verified_instance=verify))
    assert await app._local_service_token() is None
    verify.assert_not_awaited()
    app.execution.link_service()
    assert await app._local_service_token() == "grant"
    with pytest.raises(RuntimeError, match="unavailable"):
        await app._local_service_token()
    with pytest.raises(RuntimeError, match="Untrusted"):
        await app._local_service_token()
    issue.assert_called_once_with("app")
    app.execution.set_service_tool_profile("api")
    issue.side_effect = AppError("Invalid tool service signing key")
    with pytest.raises(RuntimeError, match="Invalid"):
        await app._local_service_token()


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["cloud", "review", "shell"])
async def test_non_agent_paths_never_acquire_local_grant(tmp_path, mode):
    grant = AsyncMock(return_value="test-secret")
    runtime = NativeRuntime(Path(sys.executable), tmp_path, service_token=grant)
    if mode == "cloud":
        runtime = runtime.cloud("https://example.org", AsyncMock())
    kernel = NativeKernel(
        runtime, Mock(), review_request=Mock() if mode == "review" else None, user_shell=mode == "shell",
    )
    context = SimpleNamespace(cwd=str(tmp_path))
    host = HostCallbacks(context, {"primary": {
        "enabled": True, "base_url": "http://127.0.0.1/v1", "model": "test",
    }}, None)
    with (
        patch("agent.adapters.protocol.native.local_thread_options", return_value={}),
        patch("agent.adapters.protocol.native.connect_thread", side_effect=RuntimeError("captured")) as connect,
        pytest.raises(RuntimeError, match="captured"),
    ):
        await kernel._execute(SimpleNamespace(context=context), host, Mock())
    grant.assert_not_awaited()
    config, _, extensions = connect.call_args.args[3:6]
    assert "HELIX_MCP_TOKEN" not in (config.env or {})
    assert "helix" not in extensions.get("mcp_servers", {})


@asynccontextmanager
async def _service(repository_root, tmp_path):
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "sidecars.helix.tests.serve_local", "--level", "ERROR",
        cwd=repository_root, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        env={**os.environ, "HELIX_HOME": str(tmp_path), "HELIX_MCP_AUTH_KEY": signing_key().decode()},
    )
    try:
        port = int(await process.stdout.readline())
        with patch.object(config, "BASE_URL", f"http://127.0.0.1:{port}"):
            manager = ServerManage(Mock(spec=ServiceRuntimeSpec))
            try:
                assert await manager.wait_until_ready(8, 0.1)
                yield manager
                await manager.stop()
                await asyncio.wait_for(process.wait(), timeout=5)
            finally:
                await manager.close()
    finally:
        await close_fixture_process(process)


@pytest.mark.anyio
async def test_real_kernel_discovers_and_calls_local_service_and_replaces_scope(tmp_path, repository_root, monkeypatch):
    monkeypatch.setattr("infrastructure.services.tool_credentials.default_state_home", lambda **kwargs: tmp_path / "user")
    resources = ExecutionResources(issue_token=issue_tool_token)
    app = composition.ApplicationHost.__new__(composition.ApplicationHost)
    app.execution = resources
    runtime = NativeRuntime.discover(
        repository_root, tmp_path, service_token=app._local_service_token,
        extension_settings=lambda _: ((), {}), mcp_menu=lambda: resources.external_mcp,
    )
    if runtime.binary is None or not runtime.binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    history = Mock()
    history.read_transcript.return_value = []
    sessions = NativeSessions(runtime, history, lambda: str(tmp_path), Mock(), str)
    kernel = NativeKernel(runtime, history, sessions=sessions)
    prompts = []
    events = Mock()
    approve = AsyncMock(return_value=SimpleNamespace(decision="accept", source="user", reason="user"))

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            prompts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            item = {
                "type": "function_call", "call_id": "call_idle", "name": "query_idle",
                "namespace": "mcp__helix", "arguments": "{}",
            } if len(prompts) == 1 else {
                "type": "message", "role": "assistant", "id": f"message_{len(prompts)}",
                "content": [{"type": "output_text", "text": "done"}],
            }
            response = {"id": f"response_{len(prompts)}"}
            for event in (
                {"type": "response.created", "response": response},
                {"type": "response.output_item.done", "item": item},
                {"type": "response.completed", "response": response},
            ):
                self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())

    async def execute(key):
        ctx = SimpleNamespace(
            cwd=str(tmp_path), cid="client", sid="session", session_state=None, turn_id=key,
            permissions=PermissionSettings("read-only", "on-request"),
            approval_coordinator=SimpleNamespace(request_outcome=approve),
        )
        host = HostCallbacks(ctx, {"primary": {
            "enabled": True, "base_url": f"http://127.0.0.1:{model.server_port}/v1",
            "model": "local-test", "route": "responses",
        }}, None)
        sink = NativeOutput(AsyncMock(), events, Mock(), {}, {}, AsyncMock(), set(), host=host)
        execution = SimpleNamespace(
            context=ctx, message=key, system_message="", additional_context=(), input_payload={}, goal=None,
        )
        result = await kernel._execute(execution, host, sink)
        assert result.ok, result.error
        connection = sessions.connections["client", "session"]
        if connection.inventory:
            await connection.inventory
        return connection.tid

    def catalog(prompt):
        return {entry["name"] for tool in prompt["tools"] if tool.get("name") == "mcp__helix"
                for entry in tool["tools"]}

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model:
        worker = threading.Thread(target=model.serve_forever, daemon=True)
        worker.start()
        try:
            async with asyncio.timeout(60), _service(repository_root, tmp_path / "runtime") as manager:
                app.service_runtime = SimpleNamespace(manager=manager)
                resources.link_service(tool_profile="app")
                tid = await execute("app")
                assert len(prompts) == 2
                assert "idle snapshot" in str(prompts[1]["input"])
                assert "device_snapshot" in catalog(prompts[0])
                assert "security_digest" not in catalog(prompts[0])
                assert resources.service_token() not in str(prompts)
                assert any("query_idle" in service.tools for service in resources.external_mcp.observed_services)
                resources.set_service_tool_profile("api")
                assert not resources.external_mcp.observed_services
                assert await execute("api") == tid
                assert "device_snapshot" not in catalog(prompts[-1])
                assert "security_digest" in catalog(prompts[-1])
                resources.unlink_service()
                assert await execute("unlinked") == tid
                assert not catalog(prompts[-1])
        finally:
            await sessions.close()
            model.shutdown()
            worker.join()
    completed = [call for call in events.append.call_args_list if call.args[0] == "tool.completed"]
    assert len(completed) == 1 and "query_idle" in completed[0].kwargs["payload"]["name"]
