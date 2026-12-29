# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.adapters.protocol.native_callbacks import (
    HostCallbacks,
    host_tools,
)


def test_external_mcp_cannot_be_registered_as_dynamic_tools():
    tools = [
        {"name": "lookup", "meta": {"external": True}},
        {"name": "mcp__docs__lookup", "meta": {"service": True}},
        {"name": "lookup", "meta": {"external": True, "service": True}},
    ]
    assert host_tools([{**tool, "inputSchema": {}} for tool in tools]) == {}


@pytest.mark.anyio
@pytest.mark.parametrize("decision, expected", [
    ("accept", "accept"), ("cancel", "cancel"), ("acceptForSession", "decline"), ("decline", "decline"),
])
async def test_native_mcp_approval_is_explicit_and_bound_to_current_thread(decision, expected):
    ask = AsyncMock(return_value=SimpleNamespace(decision=decision, source="user", reason="user"))
    context = SimpleNamespace(
        sid="session", turn_id="local", permissions=SimpleNamespace(approval_policy="on-request"),
        approval_coordinator=SimpleNamespace(request_outcome=ask),
    )
    host = HostCallbacks(context, {}, {}, None)
    host.active_turn = ("thread", "turn")
    request = {
        "mode": "form", "threadId": "thread", "turnId": "turn", "serverName": "docs",
        "requestedSchema": {"type": "object", "properties": {}},
        "_meta": {"agent_runtime_approval_kind": "mcp_tool_call", "tool_name": "lookup",
                  "tool_params": {"query": "abc"}},
    }
    method = "mcpServer/elicitation/request"
    for change in ({"threadId": "other"}, {"turnId": "wrong"}, {"_meta": {"persist": "always"}}):
        assert (await host.answer(method, {**request, **change}))["action"] == "decline"
    ask.assert_not_called()
    response = await host.answer(method, request)
    assert response["action"] == expected
    assert response["_meta"] == ({"agent_runtime_approval_cancellation_reason": "user"} if expected == "cancel" else None)
    assert ask.await_args.args[0]["arguments"] == {"query": "abc"}
    assert ask.await_args.args[0]["sid"] == "session"
    assert ask.await_args.args[0]["kernel_approval"] is True
    first = ask.await_args.args[0]["request_id"]
    assert ask.await_args.args[0]["server"] == "docs"
    assert ask.await_args.args[0]["available_decisions"] == ["accept", "decline", "cancel"]

    async def late_response(_approval):
        host.active_turn = None
        return SimpleNamespace(decision="accept")

    ask.side_effect = late_response
    assert (await host.answer(method, request))["action"] == "decline"
    assert ask.await_args.args[0]["request_id"] != first
