# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp import types as mcp_types

from infrastructure.mcp.composite_session import CompositeToolSession
from agent.application.turns.context import (
    AgentContext,
    TurnContext,
)
from agent.domain.policies import preset_permissions


def _mcp_result() -> mcp_types.CallToolResult:
    return mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text="done")],
    )


def _child_turn() -> TurnContext:
    agent = AgentContext.root("sid_root").child(
        "explore",
        "inspect",
        agent_id="agent_child",
    )
    return TurnContext.create(
        agent=agent,
        cid="cid_child",
        sid="sid_child",
        source="subagent",
        pref_config={},
        cwd="D:/workspace",
        permissions=preset_permissions("auto"),
        turn_id="turn_child",
    )


@pytest.mark.anyio
async def test_external_tools_never_reach_the_product_service() -> None:
    service = SimpleNamespace(call_tool=AsyncMock())
    session = CompositeToolSession(service_session=service)
    with pytest.raises(KeyError):
        await session.call_tool("mcp__docs__lookup", {"query": "context"})
    service.call_tool.assert_not_awaited()


@pytest.mark.anyio
async def test_service_tool_does_not_receive_turn_context() -> None:
    service = SimpleNamespace(
        call_tool=AsyncMock(return_value=_mcp_result()),
    )
    session = CompositeToolSession(service_session=service)

    await session.call_tool(
        "service_tool",
        {"value": 1},
        meta={"domain": "service"},
        call_id="call_service",
        turn_context=_child_turn(),
        pref_config={"local": True},
    )

    service.call_tool.assert_awaited_once_with(
        "service_tool",
        {"value": 1},
        read_timeout_seconds=None,
        progress_callback=None,
        meta={"domain": "service"},
    )
