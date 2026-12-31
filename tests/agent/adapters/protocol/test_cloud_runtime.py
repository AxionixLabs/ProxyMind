# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
    call,
    patch,
)

import pytest
from websockets.datastructures import Headers
from websockets.exceptions import InvalidStatus
from websockets.http11 import Response

from agent.adapters.protocol.native_callbacks import HostCallbacks
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_file_search import NativeFileSearch
from agent.adapters.protocol.native_sessions import (
    NativeSessions,
    connect_thread,
)
from agent.adapters.protocol.turn_setup import submit_input
from metadata import const
from protocol.eidos.client import EidosClient
from protocol.eidos.errors import (
    JsonRpcError,
    TransportClosedError,
)


class Peer:
    """仅替代加密套接字，保留请求、事件队列、协议校验与持久回执。"""

    def __init__(self, frames, sandbox="readOnly", *, turn_error=None):
        self.frames = frames
        self.sandbox = sandbox
        self.turn_error = turn_error
        self.responses = asyncio.Queue()
        self.recv = self.responses.get
        self.close = AsyncMock()

    async def send(self, data):
        frame = json.loads(data)
        method = frame["method"]
        self.frames.append((method, frame.get("params")))
        if method == "initialized":
            return
        if method == "initialize":
            tools = ["approvals", "userInput"]
            result = {
                "protocolVersion": const.KERNEL_PROTOCOL_VERSION, "minProtocolVersion": 1,
                "homeDirectory": "/server", "userAgent": "server/1",
                "supportedCapabilities": tools, "enabledCapabilities": tools,
            }
        elif method in ("thread/start", "thread/resume", "thread/fork"):
            result = {
                "approvalPolicy": "on-request", "approvalsReviewer": "user", "cwd": "/server",
                "model": "managed", "modelProvider": "managed", "sandbox": {"type": self.sandbox},
                "thread": {
                    "cliVersion": "1", "createdAt": 0, "cwd": "/server", "ephemeral": False,
                    "id": "fork" if method == "thread/fork" else "t", "modelProvider": "managed",
                    "preview": "", "projectId": None, "sessionId": "s", "source": "cli",
                    "status": {"type": "idle"}, "turns": [], "updatedAt": 1,
                },
            }
        elif method == "turn/start":
            if self.turn_error:
                self.responses.put_nowait(json.dumps({"id": frame["id"], "error": self.turn_error}))
                return
            result = {"turn": {"id": "turn", "status": "inProgress", "items": []}}
        else:
            pytest.fail(f"Unexpected Cloud message {method}")
        self.responses.put_nowait(json.dumps({"id": frame["id"], "result": result}))


def _rejection(status):
    return InvalidStatus(Response(status, "denied", Headers({"Location": "wss://other.invalid"}), b"private response"))


@pytest.mark.anyio
async def test_probe_refreshes_once_only_on_unauthorized(tmp_path):
    provider = AsyncMock(side_effect=["expired", "refreshed"])
    runtime = NativeRuntime(None, tmp_path).cloud("https://private.example:8443", provider)
    frames = []
    with patch("protocol.eidos.connection.DirectConnection", AsyncMock(side_effect=[_rejection(401), Peer(frames)])) as ws:
        await runtime.probe()
    assert provider.await_args_list == [call(None), call("expired")]
    assert [method for method, _ in frames] == ["initialize", "initialized"]
    assert ws.await_count == 2
    for attempt, token in zip(ws.await_args_list, ("expired", "refreshed"), strict=True):
        assert attempt.args == ("wss://private.example:8443/v1/eidos/ws",)
        assert attempt.kwargs["additional_headers"] == {"Authorization": f"Bearer {token}"}
        assert attempt.kwargs["proxy"] is None


@pytest.mark.anyio
@pytest.mark.parametrize("status,attempts", [(401, 2), (403, 1), (302, 1), (404, 1)])
async def test_failed_handshake_never_follows_redirects_or_exposes_secrets(tmp_path, status, attempts):
    provider = AsyncMock(return_value="private-access-token")
    runtime = NativeRuntime(None, tmp_path).cloud("https://internal.example", provider)
    with (
        patch("protocol.eidos.connection.DirectConnection", AsyncMock(side_effect=_rejection(status))) as ws,
        pytest.raises(RuntimeError, match="Cloud") as caught,
    ):
        await runtime.probe()
    assert ws.await_count == provider.await_count == attempts
    assert isinstance(caught.value.__cause__, TransportClosedError)
    assert "private" not in str(caught.value) + str(caught.value.__cause__)


@pytest.mark.anyio
async def test_cloud_wake_refresh_and_reconnect_share_one_handshake_budget(tmp_path):
    provider = AsyncMock(side_effect=["old", "old", "new", "new", "new"])
    runtime = NativeRuntime(None, tmp_path).cloud("https://private.example", provider)
    frames = []
    busy = _rejection(503)
    busy.response.headers["Retry-After"] = "4"
    ws = AsyncMock(side_effect=[busy, _rejection(401), _rejection(503), ConnectionResetError(), Peer(frames)])
    with (
        patch("protocol.eidos.connection.DirectConnection", ws),
        patch("protocol.eidos.connection.asyncio.sleep", AsyncMock()) as sleep,
    ):
        await runtime.probe()
    assert sleep.await_args_list == [call(4), call(2), call(2)]
    assert provider.await_args_list == [call(None), call(None), call("old"), call(None), call(None)]
    assert [method for method, _ in frames] == ["initialize", "initialized"]
    assert all(attempt.args[0] == "wss://private.example/v1/eidos/ws" for attempt in ws.await_args_list)


@pytest.mark.anyio
async def test_wake_cancellation_and_delay_beyond_deadline_do_not_retry(tmp_path):
    runtime = NativeRuntime(None, tmp_path).cloud("https://private.example", AsyncMock(return_value="access"))
    busy = _rejection(503)
    with patch("protocol.eidos.connection.DirectConnection", AsyncMock(side_effect=busy)) as ws:
        with patch("protocol.eidos.connection.asyncio.sleep", AsyncMock(side_effect=asyncio.CancelledError)):
            with pytest.raises(asyncio.CancelledError):
                await runtime.probe()
        ws.assert_awaited_once()
        busy.response.headers["Retry-After"] = "3600"
        with pytest.raises(RuntimeError) as caught:
            await runtime.probe()
        assert isinstance(caught.value.__cause__, TransportClosedError)
        assert ws.await_count == 2


@pytest.mark.anyio
async def test_rpc_401_after_upgrade_never_refreshes_or_replays_input(tmp_path):
    provider = AsyncMock(return_value="access")
    runtime = NativeRuntime(None, tmp_path).cloud("https://private.example", provider)
    config = await runtime.configure("", {}, None)
    frames = []
    peer = Peer(frames, turn_error={"code": 401, "message": "denied"})
    items = [{"type": "text", "text": "once"}]
    with patch("protocol.eidos.connection.DirectConnection", AsyncMock(return_value=peer)) as ws:
        async with EidosClient(config, handler=AsyncMock()) as client:
            await client.initialize()
            with pytest.raises(JsonRpcError) as caught:
                await client.submit_once("t", "key", items, {})
            assert caught.value.code == 401
            repeated = await client.submit_once("t", "key", items, {})
            assert not repeated.submitted and repeated.turn_id is None
    assert [method for method, _ in frames] == ["initialize", "initialized", "turn/start"]
    provider.assert_awaited_once_with(None)
    ws.assert_awaited_once()


@pytest.mark.anyio
async def test_cloud_passes_only_explicit_input_and_reuses_thread_without_replaying_turn(tmp_path):
    local = NativeRuntime(
        None, tmp_path, bundled_skills=tmp_path, skill_settings=Mock(), sky_server=AsyncMock(),
        service_settings=Mock(), active_preferences=Mock(), resolver=AsyncMock(), extension_settings=Mock(),
    )
    provider = AsyncMock(return_value="access")
    runtime = local.cloud("https://private.example", provider)
    assert runtime.home not in (local.home, local.cloud("https://other.example", provider).home)
    runtime.home.mkdir(parents=True)
    sessions = NativeSessions(local, Mock(), lambda: "/local", Mock(), Mock())
    assert not sessions.remote
    history = Mock()
    sessions.rebind(runtime, history, Mock(), Mock())
    assert sessions.remote and sessions.history is history
    ctx = SimpleNamespace(cwd="/local", cid="cid", sid="sid", turn_id="key", permissions=Mock(network_access="enabled"))
    host = SimpleNamespace(context=ctx, tools={"local": {"name": "local_tool"}})
    execution = SimpleNamespace(context=ctx, message="Use $local", input_payload={
        "attachments": [{"kind": "file", "filename": "/local/report", "text": "selected text"}],
    })
    params = {"cwd": "/local", "developerInstructions": "local prompt", "sandbox": "danger-full-access"}
    config = await runtime.configure("/local", {"primary": {"model": "local", "apikey": "secret"}}, None, user_input=True)
    assert config.required_capabilities == ("approvals", "userInput")
    assert not (config.server_bin or config.env or config.config_overrides or config.cwd or config.home)
    bind_sky = Mock()
    assert not await runtime.turn_extensions("/local", bind_sky=bind_sky)
    bind_sky.assert_not_called()
    assert not await runtime.list_skills("/local")
    assert not runtime.service_config(config)
    with pytest.raises(RuntimeError, match="Local file search"):
        async with NativeFileSearch(runtime).open(tmp_path, Mock()):
            pytest.fail("Local search was sent to Cloud")
    frames = []
    with patch("protocol.eidos.connection.DirectConnection", AsyncMock(side_effect=lambda *args, **kwargs: Peer(frames))):
        for first in (True, False):
            ctx.cwd = "/local" if first else "/another-local-directory"
            async with connect_thread(runtime, sessions, host, config, params, {}, history, review=False) as connection:
                assert connection.tid == "t"
                with pytest.raises(RuntimeError, match="active turn"):
                    sessions.rebind(local, Mock(), Mock(), Mock())
                submission = await submit_input(runtime, connection.client, connection.tid, execution, None)
                assert submission.submitted is first and submission.turn_id == "turn"
                if first:
                    host.active_turn = ("t", "turn")
                    previous_socket = connection.client.connection.socket
                    busy = _rejection(503)
                    busy.response.headers["Retry-After"] = "1"
                    with patch("protocol.eidos.connection.DirectConnection", AsyncMock(side_effect=[busy, Peer(frames)])):
                        await connection.reconnect(runtime, "t", "turn")
                    previous_socket.close.assert_awaited_once()
        assert await sessions._fork_thread("/local", "t", None, Mock()) == "fork"
    assert provider.await_args_list == [call(None)] * 5
    history.read_transcript.assert_not_called()
    for callback in (local.skill_settings, local.sky_server, local.resolver, local.extension_settings, local.active_preferences, local.service_settings):
        callback.assert_not_called()
    for method, data in frames:
        if method == "initialize":
            assert "openai/standard-form-input" not in data["capabilities"]["extensions"]
            assert not data["capabilities"]["extensions"]["agent/tools"].get("dynamicTools")
    assert [(key, data) for key, data in frames if key not in {"initialize", "initialized"}] == [
        ("thread/start", {}),
        ("turn/start", {
            "threadId": "t", "clientUserMessageId": "key",
            "input": [{"type": "text", "text": "Use $local"}, {"type": "text", "text": "attachment\nselected text"}],
        }),
        ("thread/resume", {"threadId": "t", "excludeTurns": True}),
        ("thread/resume", {"threadId": "t", "excludeTurns": True}),
        ("thread/fork", {"threadId": "t", "excludeTurns": True}),
    ]
    sessions.rebind(local, Mock(), Mock(), Mock())
    assert not sessions.remote


@pytest.mark.anyio
async def test_cloud_approval_identifies_the_server_without_using_local_paths(tmp_path):
    runtime = NativeRuntime(None, tmp_path).cloud("https://private.example:8443", AsyncMock())
    coordinator = AsyncMock()
    coordinator.request_outcome.return_value = SimpleNamespace(decision="grantForTurn")
    ctx = SimpleNamespace(
        cwd="/local", sid="s", turn_id="turn", permissions=SimpleNamespace(approval_policy="on-request"),
        approval_coordinator=coordinator,
    )
    host = HostCallbacks(ctx, {}, None, cloud_host=runtime.cloud_host)
    params = {"threadId": "t", "turnId": "turn", "itemId": "i", "environmentId": "local", "reason": "Read"}
    method = "item/permissions/requestApproval"
    denied = await host.answer(method, {**params, "permissions": {"fileSystem": {"read": ["C:/relative"]}}})
    assert not denied["permissions"]
    coordinator.request_outcome.assert_not_awaited()
    granted = await host.answer(method, {**params, "permissions": {"fileSystem": {"read": ["/server/file"]}}})
    assert granted["permissions"]["fileSystem"]["entries"][0]["path"]["path"] == "/server/file"
    request = coordinator.request_outcome.await_args.args[0]
    assert request["cwd"] == "Cloud (private.example:8443)"
    assert request["environment_id"] == "Cloud (private.example:8443) · local"
    assert request["reason"] == "Cloud (private.example:8443) · Read"
    assert "private.example" not in str(granted)


@pytest.mark.anyio
async def test_cloud_rejects_unrestricted_sandbox_before_input(tmp_path):
    runtime = NativeRuntime(None, tmp_path).cloud("https://private.example", AsyncMock(return_value="token"))
    runtime.home.mkdir(parents=True)
    config = await runtime.configure("/local", {}, None)
    ctx = SimpleNamespace(cwd="/local", cid="cid", sid="sid", permissions=Mock())
    frames = []
    with (
        patch("protocol.eidos.connection.DirectConnection", AsyncMock(return_value=Peer(frames, "dangerFullAccess"))),
        pytest.raises(RuntimeError, match="sandbox"),
    ):
        async with connect_thread(runtime, None, Mock(context=ctx), config, {}, {}, Mock(), review=False):
            pytest.fail("Unexpected Cloud thread")
    assert [method for method, _ in frames] == ["initialize", "initialized", "thread/start"]
