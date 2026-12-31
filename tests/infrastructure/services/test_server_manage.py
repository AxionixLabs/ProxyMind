# -*- coding: utf-8 -*-

import hmac
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from infrastructure.errors import AppError
from infrastructure.services import (
    server_manager,
    tool_credentials,
)
from infrastructure.services.runtime_setup import resolve_service_runtime
from infrastructure.services.server_manager import ServerManage


@pytest.fixture(autouse=True)
def _private_state(tmp_path: Path):
    with patch.object(tool_credentials, "default_state_home", return_value=tmp_path / "state"):
        yield


def _probe_manager(tmp_path: Path, transport: httpx.MockTransport) -> ServerManage:
    spec = resolve_service_runtime(
        platform="darwin",
        cache_root=tmp_path / "runtimes",
        level="INFO",
        packaged=False,
        application_root=str(Path(server_manager.__file__).resolve().parents[2]),
    )
    client = httpx.AsyncClient(base_url=server_manager.config.BASE_URL, transport=transport)
    with patch.object(server_manager.httpx, "AsyncClient", return_value=client):
        return ServerManage(spec)


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["old_version", "missing_scope", "bad_proof", "not_service"])
async def test_never_controls_or_sends_tokens_to_unknown_listeners(tmp_path: Path, failure: str) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.path == "/healthz"
        assert "authorization" not in request.headers
        body = {"ok": True, "service": "tool-service", "transport": "streamable-http"}
        if failure == "not_service":
            return httpx.Response(404)
        if failure != "old_version":
            body["mcp_profiles"] = ["app"] if failure == "missing_scope" else ["app", "api"]
            body.update(instance="0" * 32, proof="invalid")
        return httpx.Response(200, json=body)

    server = _probe_manager(tmp_path, httpx.MockTransport(respond))
    try:
        with patch.object(server, "spawn") as spawn, patch.object(server_manager, "issue_tool_token") as issue:
            for operation in (server.ensure_running, server.restart, server.stop):
                with pytest.raises(AppError, match="port"):
                    await operation()
            spawn.assert_not_called()
            issue.assert_not_called()
    finally:
        await server.close()


@pytest.mark.anyio
async def test_verified_shared_service_reuses_listener_and_only_requests_its_own_shutdown(tmp_path: Path) -> None:
    key = tool_credentials.signing_key()
    instance = "a" * 32
    challenges = set()
    accepted = []

    def respond(request: httpx.Request) -> httpx.Response:
        if accepted:
            raise httpx.ConnectError("closed")
        if request.url.path == "/shutdown":
            assert request.method == "POST"
            expected = hmac.digest(key, f"shutdown:{instance}".encode(), "sha256").hex()
            assert request.headers["authorization"] == f"Bearer {expected}"
            accepted.append(True)
            return httpx.Response(202)
        assert request.url.path == "/healthz"
        challenge = request.url.params["challenge"]
        challenges.add(challenge)
        proof = hmac.digest(key, f"health:{instance}:{challenge}".encode(), "sha256").hex()
        return httpx.Response(200, json={
            "ok": True, "service": "tool-service", "transport": "streamable-http",
            "mcp_profiles": ["app", "api"], "instance": instance, "proof": proof,
        })

    server = _probe_manager(tmp_path, httpx.MockTransport(respond))
    try:
        with patch.object(server, "spawn") as spawn, patch.object(server, "probe_mcp_bootstrap", return_value=True):
            await server.ensure_running()
            await server.stop()
            spawn.assert_not_called()
    finally:
        await server.close()
    assert accepted == [True]
    assert len(challenges) == 2


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["", "wrong_service", "missing_tools", "bad_result", "bad_session"])
async def test_probe_only_initializes_and_closes_the_same_session(tmp_path: Path, failure: str) -> None:
    methods = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/tools/mcp"
        assert request.headers["authorization"] == "Bearer probe-credential"
        methods.append(request.method)
        if request.method == "DELETE":
            assert request.headers["mcp-session-id"] == "bootstrap"
            return httpx.Response(200)
        assert request.method == "POST"
        payload = json.loads(request.content)
        assert payload["method"] == "initialize"
        result = {
            "protocolVersion": payload["params"]["protocolVersion"],
            "serverInfo": {"name": "other" if failure == "wrong_service" else "tool-service", "version": "1"},
            "capabilities": {} if failure == "missing_tools" else {"tools": {}},
        }
        return httpx.Response(
            200,
            headers={"mcp-session-id": "bad session" if failure == "bad_session" else "bootstrap"},
            json={"jsonrpc": "2.0", "id": payload["id"], "result": {} if failure == "bad_result" else result},
        )

    server = _probe_manager(tmp_path, httpx.MockTransport(respond))
    try:
        with patch.object(server_manager, "issue_tool_token", return_value="probe-credential") as issue:
            assert await server.probe_mcp_bootstrap() is (not failure)
            issue.assert_called_once_with("probe", ttl_sec=30)
    finally:
        await server.close()
    assert methods == (["POST"] if failure == "bad_session" else ["POST", "DELETE"])


@pytest.mark.anyio
async def test_spawn_uses_configured_working_directory(
    monkeypatch,
    tmp_path,
) -> None:
    calls = []

    async def create_subprocess(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(pid=1234)

    monkeypatch.setattr(
        server_manager.asyncio,
        "create_subprocess_exec",
        create_subprocess,
    )

    source = Path(server_manager.__file__).resolve().parents[2]
    spec = resolve_service_runtime(
        platform="darwin",
        cache_root=tmp_path / "runtimes",
        level="INFO",
        packaged=False,
        application_root=str(source),
    )
    server = ServerManage(spec, env={"HELIX_MCP_AUTH_KEY": "untrusted", "HELIX_HOME": str(tmp_path)})
    try:
        assert not (tmp_path / "state").exists()
        await server.spawn()
        await server.spawn()
    finally:
        await server.close()

    assert calls[0][0] == (sys.executable, "-m", "sidecars.helix.service", "--level", "INFO")
    assert calls[0][1]["cwd"] == str(source)
    assert len(calls) == 2
    for _, kwargs in calls:
        assert kwargs["env"]["HELIX_MCP_AUTH_KEY"] == tool_credentials.signing_key().decode()
        assert kwargs["env"]["HELIX_HOME"] == str(tmp_path)
    assert server.env["HELIX_MCP_AUTH_KEY"] == "untrusted"


@pytest.mark.anyio
async def test_spawn_rejects_untrusted_source_root(tmp_path: Path) -> None:
    spec = resolve_service_runtime(
        platform="darwin",
        cache_root=tmp_path / "runtimes",
        level="INFO",
        packaged=False,
        application_root=str(tmp_path),
    )
    server = ServerManage(spec)
    try:
        with patch.object(server_manager.asyncio, "create_subprocess_exec") as spawn:
            with pytest.raises(AppError, match="trusted"):
                await server.spawn()
            spawn.assert_not_called()
    finally:
        await server.close()
