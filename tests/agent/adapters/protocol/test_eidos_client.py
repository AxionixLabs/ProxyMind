# -*- coding: utf-8 -*-

import asyncio
import json
import os
import re
import sys
from unittest.mock import (
    AsyncMock,
    patch,
)

import pytest

from protocol.eidos.client import (
    EidosClient,
    EidosConfig,
)
from protocol.eidos.errors import (
    EidosError,
    TransportClosedError,
)
from protocol.eidos.receipts import ReceiptStore
from protocol.schema import eidos


@pytest.mark.anyio
async def test_waiting_approval_does_not_block_nested_rpc_or_interrupt(tmp_path):
    # 用独立进程覆盖真实管道、交错请求号、回执撤销和 EOF。
    script = tmp_path / "peer.py"
    script.write_text("""
import json
import os
def send(**data):
    print(json.dumps(data), flush=True)

assert json.loads(input())["method"] == "initialize"
send(id=1, result=dict(protocolVersion=1, minProtocolVersion=1, homeDirectory=os.environ["AGENT_HOME"],
                       supportedCapabilities=["approvals"], enabledCapabilities=["approvals"], userAgent="test/1"))
assert json.loads(input())["method"] == "initialized"
send(id=2, method="item/fileChange/requestApproval", params=dict(threadId="t", turnId="r", itemId="i"))
lookup = json.loads(input())
assert lookup["method"] == "thread/goal/get"
send(id=lookup["id"], result={"goal": None})
stop = json.loads(input())
assert stop["method"] == "turn/interrupt"
send(method="serverRequest/resolved", params=dict(requestId=2))
send(id=stop["id"], result={})
last = json.loads(input())
assert last["method"] == "thread/goal/get"
send(id=last["id"], result={"goal": None})
""", encoding="utf-8")
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(method, params):
        assert method == "item/fileChange/requestApproval"
        await client.request("thread/goal/get", {"threadId": "t"}, response_model=eidos.ThreadGoalGetResponse)
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    # 解释器用独立目录下的入口启动，不修改真实内核或进程环境。
    launch = asyncio.create_subprocess_exec

    async def peer(binary, *args, **kwargs):
        assert args == ("--listen", "stdio://")
        return await launch(binary, str(script), **kwargs)

    config = EidosConfig(sys.executable, str(tmp_path), env={}, required_capabilities=("approvals",))
    async with asyncio.timeout(5):
        with patch("asyncio.create_subprocess_exec", side_effect=peer):
            async with EidosClient(config, handler=handler) as client:
                await client.initialize()
                await started.wait()
                await client.turn_interrupt("t", "r")
                await cancelled.wait()
                await client.request("thread/goal/get", {"threadId": "t"}, response_model=eidos.ThreadGoalGetResponse)
                with pytest.raises(TransportClosedError):
                    await client.next_notification()
                assert not client.connection.pending and not client.interactions.tasks


@pytest.mark.anyio
async def test_pending_events_precede_start_ack_and_are_consumed_once():
    client = EidosClient(EidosConfig(sys.executable, "."))
    client.initialized = True

    async def start(method, params, timeout):
        assert method == "turn/start"
        turn = {"id": "r", "status": "completed", "items": []}
        for owner in ("other", "t"):
            client.events.route("turn/completed", {"threadId": owner, "turn": turn})
        return {"turn": turn}

    client.connection.request = AsyncMock(side_effect=start)
    try:
        for expected in (True, False):
            ticket = await client.submit_once("t", "x", [{"type": "text", "text": "test"}], {})
            assert ticket.submitted is expected
            if expected:
                assert (await client.wait_for_turn_completed("r")).turn.status.value == "completed"
        client.connection.request.assert_awaited_once()
        assert not client.events.turns and not client.events.starting
        assert (await client.next_notification()).payload.thread_id == "other"
        assert client.events.general.queue.empty()
    finally:
        await client.close()


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["timeout", "disconnect", "resolved", "complete", "success"])
async def test_tool_identity_is_durable_and_late_replies_are_ignored(tmp_path, mode):
    path = tmp_path / "receipts.sqlite3"
    entered = asyncio.Event()
    done = asyncio.Event()
    attempts = []
    params = {"callId": "c", "threadId": "t", "turnId": "u", "arguments": {"key": "private-input"}}

    async def invoke(method, payload):
        attempts.append(method)
        entered.set()
        try:
            if mode != "success":
                await asyncio.Future()
            return {"success": True, "contentItems": [{"text": "private-output"}]}
        finally:
            done.set()

    async with asyncio.timeout(4):
        with ReceiptStore(str(path)) as store:
            client = EidosClient(EidosConfig(sys.executable, ".", receipts=store, callback_timeout=.2), handler=invoke)
            client.interactions.enabled.add("dynamicTools")
            send = AsyncMock()
            client.connection.send = send
            client._incoming("item/tool/call", params, 7)
            client._incoming("item/tool/call", params, 7)
            await entered.wait()
            if mode == "resolved":
                client._incoming("serverRequest/resolved", {"requestId": 7}, None)
            if mode == "complete":
                client._incoming("turn/completed", {"threadId": "t", "turn": {
                    "id": "u", "status": "interrupted", "items": [],
                }}, None)
            if mode == "disconnect":
                await client.close()
            await done.wait()
            await client.close()
            if mode in ("timeout", "success"):
                send.assert_awaited_once()
                assert ("error" in send.await_args.args[0]) == (mode == "timeout")
            else:
                send.assert_not_awaited()
        with ReceiptStore(str(path)) as store:
            assert store.claim(("tool", "t", json.dumps(["u", "c"])), params).state == (
                "succeeded" if mode == "success" else "unknown"
            )
        assert attempts == ["item/tool/call"]
        assert b"private-input" not in path.read_bytes() and b"private-output" not in path.read_bytes()


def test_two_connections_cannot_claim_the_same_submission(tmp_path):
    path = str(tmp_path / "claims.sqlite3")
    with ReceiptStore(path) as a, ReceiptStore(path) as b:
        key = ("turn", "thread", "token")
        assert a.claim(key, {"input": "one"}) is None
        assert b.claim(key, {"input": "one"}).state == "unknown"
        with pytest.raises(EidosError):
            b.claim(key, {"input": "two"})
        a.record(key, "accepted", "t", {"turnId": "t"})
        assert b.turn("thread", "token").turn_id == "t"


@pytest.mark.anyio
@pytest.mark.parametrize("invalid", [
    {"minProtocolVersion": 2}, {"protocolVersion": 0}, {"supportedCapabilities": []},
    {"enabledCapabilities": []}, {"userAgent": "other/2"}, {"homeDirectory": "unrelated"},
])
async def test_reject_mismatched_handshake_before_enabling_interactions(tmp_path, invalid):
    config = EidosConfig(sys.executable, str(tmp_path), expected_version="1", required_capabilities=("approvals",))
    client = EidosClient(config, handler=AsyncMock())
    client.connection.request = AsyncMock(return_value={
        "homeDirectory": str(tmp_path), "userAgent": "test/1", "protocolVersion": 1,
        "minProtocolVersion": 1, "supportedCapabilities": ["approvals"], "enabledCapabilities": ["approvals"],
        **invalid,
    })
    client.connection.send = AsyncMock()
    try:
        with pytest.raises(EidosError):
            await client.initialize()
        assert not client.initialized and not client.interactions.enabled
        client.connection.send.assert_not_awaited()
    finally:
        await client.close()


@pytest.mark.anyio
async def test_cancelled_approval_cannot_respond_after_cleanup():
    entered, cleaned = asyncio.Event(), asyncio.Event()

    async def answer(method, payload):
        entered.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            await asyncio.sleep(0)
            cleaned.set()
            return {"decision": "accept"}

    client = EidosClient(EidosConfig(sys.executable, "."), handler=answer)
    client.connection.send = AsyncMock()
    client.interactions.enabled.add("approvals")
    async with asyncio.timeout(3):
        client._incoming("item/commandExecution/requestApproval", {"threadId": "t", "turnId": "x"}, "approve")
        await entered.wait()
        client._incoming("serverRequest/resolved", {"requestId": "approve"}, None)
        await client.close()
    assert cleaned.is_set() and not client.interactions.tasks
    client.connection.send.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("url", ["ws://server.invalid", "wss://u:p@host", "wss://host/?token=x", "wss://host#x"])
async def test_remote_rejects_unsafe_address_and_local_process_options(url):
    with pytest.raises(ValueError):
        async with EidosClient(EidosConfig(server_url=url)):
            pytest.fail("不应建立连接")
    with pytest.raises(EidosError):
        async with EidosClient(EidosConfig(server_url="wss://host", env={"AGENT_MODEL_KEY": "private"})):
            pytest.fail("不应转发本地凭据")


@pytest.mark.anyio
async def test_websocket_native_server_authentication_and_reconnect(tmp_path):
    binary = os.environ.get("EIDOS_SERVER_BIN")
    if not binary:
        pytest.skip("Requires EIDOS_SERVER_BIN")
    token = tmp_path / "ws.token"
    token.write_text("local-test-credential", encoding="ascii")
    token.chmod(0o600)
    env = {name: value for name, value in os.environ.items() if name in {"PATH", "SYSTEMROOT", "TEMP", "TMPDIR"}}
    env.update(HOME=str(tmp_path), AGENT_HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    proc = await asyncio.create_subprocess_exec(
        binary, "--listen", "ws://127.0.0.1:0", "--ws-auth", "capability-token", "--ws-token-file", str(token),
        cwd=tmp_path, env=env, stderr=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(15):
            while line := await proc.stderr.readline():
                if match := re.search(rb"ws://127\.0\.0\.1:\d+", line):
                    url = match[0].decode()
                    break
            else:
                pytest.fail("未收到原生服务监听地址")
            with pytest.raises(TransportClosedError):
                async with EidosClient(EidosConfig(server_url=url, server_token="invalid")) as rejected:
                    await rejected.initialize()
            config = EidosConfig(server_url=url, server_token=token.read_text())
            assert token.read_text() not in repr(config)
            for _ in range(2):
                async with EidosClient(config) as client:
                    await client.initialize()
                    client.register_turn_notifications("thread", "turn")
                    client.unregister_turn_notifications("turn")
                    assert not client.events.turns
    finally:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
