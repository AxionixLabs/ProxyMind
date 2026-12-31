# -*- coding: utf-8 -*-

import asyncio
import sys
from unittest.mock import (
    AsyncMock,
    Mock,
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
    UnauthorizedError,
)
from protocol.eidos.receipts import ReceiptStore
from protocol.eidos.requests import ServerReply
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
async def test_approval_is_answered_once_and_late_replies_are_ignored(tmp_path, mode):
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
            return {"decision": "accept"}
        finally:
            done.set()

    async with asyncio.timeout(4):
        with ReceiptStore(str(path)) as store:
            client = EidosClient(EidosConfig(sys.executable, ".", receipts=store, callback_timeout=.2), handler=invoke)
            client.interactions.enabled.add("approvals")
            send = AsyncMock()
            client.connection.send = send
            client._incoming("item/commandExecution/requestApproval", params, 7)
            client._incoming("item/commandExecution/requestApproval", params, 7)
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
        assert attempts == ["item/commandExecution/requestApproval"]
        assert b"private-input" not in path.read_bytes() and b"private-output" not in path.read_bytes()


@pytest.mark.anyio
async def test_unsolicited_tool_request_never_reaches_host_or_receipts():
    invoke = AsyncMock()
    client = EidosClient(EidosConfig(sys.executable, "."), handler=invoke)
    client.interactions.enabled.add("approvals")
    client.connection.send = AsyncMock()
    try:
        client._incoming("item/tool/call", {"callId": "c", "threadId": "t", "turnId": "u"}, 1)
        await client.interactions.tasks[1][1]
        invoke.assert_not_awaited()
        assert "error" in client.connection.send.await_args.args[0]
    finally:
        await client.close()


def test_two_connections_cannot_claim_the_same_submission(tmp_path):
    path = str(tmp_path / "claims.sqlite3")
    with ReceiptStore(path) as a, ReceiptStore(path) as b:
        key = ("turn", "thread", "token")
        assert a.claim(key, {"input": "one"}) is None
        assert b.claim(key, {"input": "one"}).state == "unknown"
        with pytest.raises(EidosError):
            b.claim(key, {"input": "two"})
        a.record(key, "accepted", "t")
        assert b.turn("thread", "token").turn_id == "t"


def test_receipts_preserve_existing_records_without_writing_result_digests(tmp_path):
    path = str(tmp_path / "receipts.sqlite3")
    key = ("turn", "thread", "original")
    with ReceiptStore(path) as initial:
        assert "result" not in {row[1] for row in initial.db.execute("PRAGMA table_info(receipts)")}
        initial.db.execute("ALTER TABLE receipts ADD COLUMN result TEXT")
        initial.claim(key, {"input": "one"})
        initial.db.execute("UPDATE receipts SET result='historical'")

    with ReceiptStore(path) as store:
        assert store.claim(key, {"input": "one"}).state == "unknown"
        store.record(key, "accepted", "first")
        second = ("turn", "thread", "second")
        with pytest.raises(EidosError, match="未登记"):
            store.record(second, "accepted", "second")
        assert store.claim(second, {"input": "two"}) is None
        store.record(second, "accepted", "second")
        assert store.db.execute("SELECT turn, result FROM receipts ORDER BY turn").fetchall() == [
            ("first", "historical"), ("second", None),
        ]
        with pytest.raises(EidosError, match="不一致"):
            store.claim(key, {"input": "changed"})


@pytest.mark.anyio
@pytest.mark.parametrize("invalid", [
    {"minProtocolVersion": 2}, {"protocolVersion": 0}, {"supportedCapabilities": []},
    {"minProtocolVersion": 0}, {"protocolVersion": True}, {"minProtocolVersion": "1"},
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
@pytest.mark.parametrize("mode", ["success", "resolved", "disconnected", "failed", "expired", "display_error"])
async def test_question_echo_requires_a_live_request_after_writing(mode):
    entered, release = asyncio.Event(), asyncio.Event()
    sent = Mock(side_effect=ValueError("private answer") if mode == "display_error" else None)
    result = {"answers": {"q": {"answers": ["user_note: yes"]}}}
    handler = AsyncMock(return_value=ServerReply(result, sent))
    timeout = 0.02 if mode == "expired" else 3
    client = EidosClient(EidosConfig(callback_timeout=timeout), handler=handler)
    client.interactions.enabled.add("userInput")

    async def write(frame):
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            # 即使底层写入刚好完成并消耗了取消，也不得回显已撤销的请求。
            return
        if mode == "failed":
            raise TransportClosedError("write failed")

    client.connection.send = AsyncMock(side_effect=write)
    try:
        with patch.object(asyncio.get_running_loop(), "call_exception_handler") as report:
            client._incoming("item/tool/requestUserInput", {}, 8)
            task = client.interactions.tasks[8][1]
            await asyncio.wait_for(entered.wait(), 1)
            sent.assert_not_called()
            if mode == "resolved":
                client._incoming("serverRequest/resolved", {"requestId": 8}, None)
            elif mode == "disconnected":
                client.connection._fail("disconnected")
            elif mode == "expired":
                await asyncio.sleep(0.04)
            release.set()
            await task
            if mode == "display_error":
                report.assert_called_once()
                assert "private answer" not in str(report.call_args)
            else:
                report.assert_not_called()
        assert sent.call_count == int(mode in ("success", "display_error"))
        assert not client.interactions.tasks
        client.connection.send.assert_awaited_once_with({"id": 8, "result": result})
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
@pytest.mark.parametrize("url", [
    "ws://server.invalid/v1/eidos/ws", "ws://127.0.0.1/v1/eidos/ws", "ws://localhost/v1/eidos/ws",
    "wss://u:p@host/v1/eidos/ws", "wss://host/v1/eidos/ws?token=x", "wss://host/v1/eidos/ws#x",
    "wss://host/other", "wss:///v1/eidos/ws", "wss://host:65536/v1/eidos/ws",
])
async def test_remote_rejects_unsafe_address_before_login(url):
    provider = AsyncMock(return_value="access")
    with pytest.raises(ValueError):
        async with EidosClient(EidosConfig(server_url=url, token_provider=provider)):
            pytest.fail("不应建立连接")
    provider.assert_not_awaited()


@pytest.mark.anyio
async def test_remote_requires_login_and_rejects_local_options_before_connecting():
    endpoint = "wss://host.invalid/v1/eidos/ws"
    provider = AsyncMock(return_value="")
    with patch("protocol.eidos.connection.DirectConnection") as ws:
        for login in (None, provider):
            with pytest.raises(UnauthorizedError, match="/env"):
                async with EidosClient(EidosConfig(server_url=endpoint, token_provider=login)):
                    pytest.fail("未登录时不应建立连接")
        provider.assert_awaited_once_with(None)
        provider.reset_mock()
        with pytest.raises(EidosError, match="远端连接禁止携带本地启动配置"):
            config = EidosConfig(server_url=endpoint, token_provider=provider, env={"AGENT_MODEL_KEY": "private"})
            async with EidosClient(config):
                pytest.fail("不应转发本地凭据")
        with pytest.raises(EidosError, match="禁止携带远端令牌"):
            async with EidosClient(EidosConfig(sys.executable, ".", token_provider=provider)):
                pytest.fail("不应把云端凭据传入本地进程")
        provider.assert_not_awaited()
        ws.assert_not_called()
