# -*- coding: utf-8 -*-

import asyncio
import json
from unittest.mock import (
    AsyncMock,
    patch,
)

import pytest

from protocol.eidos import events
from protocol.eidos.client import (
    EidosClient,
    EidosConfig,
)
from protocol.eidos.errors import TransportClosedError


def _progress(message, *, thread="t", turn="r", item="i"):
    return {"threadId": thread, "turnId": turn, "itemId": item, "message": message}


@pytest.mark.anyio
@pytest.mark.parametrize("route", ["general", "starting", "turn", "thread"])
async def test_unread_progress_burst_preserves_rpc_and_transcript(route):
    client = EidosClient(EidosConfig())
    inbox = client.events.general
    if route == "thread":
        inbox = client.register_goal_operation("t")
    elif route == "turn":
        client.register_turn_notifications("t", "r")
        inbox = client.events.turns["r"][1]
    elif route == "starting":
        client.events.reserve("t")
        client.events.route("item/mcpToolCall/progress", _progress("previous", turn="old"))

    def frames():
        scope = {"threadId": "t", "turnId": "r"}
        item = {"type": "mcpToolCall", "id": "i", "server": "mcp", "tool": "scan", "arguments": {}}
        yield "turn/started", {"threadId": "t", "turn": {"id": "r", "items": [], "status": "inProgress"}}
        yield "item/started", {**scope, "startedAtMs": 1, "item": {**item, "status": "inProgress"}}
        yield "item/mcpToolCall/progress", _progress("first")
        yield "item/agentMessage/delta", {**scope, "itemId": "text", "delta": "甲"}
        for n in range(events._PROGRESS_CAPACITY + 1):
            yield "item/mcpToolCall/progress", _progress(str(n))
        yield "item/agentMessage/delta", {**scope, "itemId": "text", "delta": "乙"}
        yield "item/completed", {**scope, "completedAtMs": 2, "item": {**item, "status": "completed"}}
        yield "turn/completed", {"threadId": "t", "turn": {"id": "r", "items": [], "status": "completed"}}

    stream = (json.dumps({"method": method, "params": params}) for method, params in frames())
    reply = asyncio.get_running_loop().create_future()
    client.connection.pending[1] = reply

    async def receive():
        if reply.done():
            return ""
        return next(stream, '{"id":1,"result":{"ok":true}}')

    try:
        await client.connection._receive(receive)
        assert await reply == {"ok": True}
        if route == "starting":
            client.events.bind("t", "r")
            inbox = client.events.turns["r"][1]
        assert (await inbox.get()).method == "turn/started"
        assert (await inbox.get()).method == "item/started"
        assert (await inbox.get()).payload.message == str(events._PROGRESS_CAPACITY)
        assert (await inbox.get()).payload.delta == "甲"
        assert (await inbox.get()).payload.delta == "乙"
        assert (await inbox.get()).method == "item/completed"
        assert (await inbox.get()).method == "turn/completed"
        with pytest.raises(TransportClosedError):
            await inbox.get()
    finally:
        await client.close()


@pytest.mark.anyio
async def test_progress_capacity_only_limits_distinct_unread_calls_and_recovers_on_read():
    router = events.Events()
    with patch.object(events, "_PROGRESS_CAPACITY", 4):
        for params in (
            _progress("initial"), _progress("thread", thread="other"),
            _progress("turn", turn="other"), _progress("item", item="other"),
            _progress("full", item="extra"), _progress("latest"),
        ):
            router.route("item/mcpToolCall/progress", params)
        router.route("item/agentMessage/delta", {"threadId": "t", "turnId": "r", "itemId": "m", "delta": "text"})
        assert (await router.general.get()).payload.message == "latest"
        router.route("item/mcpToolCall/progress", _progress("resumed", item="extra"))
        router.close()
        for expected in ("thread", "turn", "item"):
            assert (await router.general.get()).payload.message == expected
        assert (await router.general.get()).payload.delta == "text"
        assert (await router.general.get()).payload.message == "resumed"
        with pytest.raises(TransportClosedError):
            await router.general.get()


@pytest.mark.anyio
async def test_unread_progress_spans_start_ack_and_does_not_block_approval():
    handler = AsyncMock(return_value={"decision": "accept"})
    client = EidosClient(EidosConfig(), handler=handler)
    client.interactions.enabled = {"approvals"}
    client.connection.send = AsyncMock()
    try:
        client.events.reserve("t")
        client.events.route("item/mcpToolCall/progress", _progress("queued"))
        client.events.bind("t", "r")
        client.events.route("item/mcpToolCall/progress", _progress("working"))
        approval = {"threadId": "t", "turnId": "r", "itemId": "file"}
        client.connection._dispatch({"id": 1, "method": "item/fileChange/requestApproval", "params": approval})
        await client.interactions.tasks[1][1]
        handler.assert_awaited_once_with("item/fileChange/requestApproval", approval)
        client.connection.send.assert_awaited_once_with({"id": 1, "result": {"decision": "accept"}})
        first = await client.next_turn_notification("r")
        client.events.route("item/mcpToolCall/progress", _progress("finishing"))
        client.events.close()
        assert first.payload.message == "working"
        assert (await client.next_turn_notification("r")).payload.message == "finishing"
        with pytest.raises(TransportClosedError):
            await client.next_turn_notification("r")
    finally:
        await client.close()
