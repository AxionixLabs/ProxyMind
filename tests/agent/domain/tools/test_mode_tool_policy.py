# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp import types as mcp_types

from infrastructure.mcp.tool_catalog import build_tool_context
from agent.domain.tool_policy import filter_mode_tools


def _tool(name: str, **meta):
    return {"name": name, "meta": meta}


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (
            "app",
            [
                "coding",
                "runtime",
                "inspect",
                "device",
                "framix",
                "memrix",
                "screen",
                "audio",
                "view",
                "js_repl",
                "computer",
                "external",
            ],
        ),
        (
            "api",
            [
                "coding",
                "security",
                "runtime",
                "inspect",
                "nexus",
                "view",
                "js_repl",
                "computer",
                "external",
            ],
        ),
    ],
)
def test_filter_mode_tools_applies_mode_policy(mode, expected) -> None:
    tools = [
        _tool("hidden", hidden=True),
        _tool("hidden_external", hidden=True, external=True),
        _tool("provider_coding", domain="coding"),
        _tool("coding", client_builtin=True, domain="coding"),
        _tool("security", domain="common", **{"class": "security"}),
        _tool("runtime", domain="common", **{"class": "runtime"}),
        _tool("inspect", domain="common", **{"class": "inspect"}),
        _tool("device", domain="device"),
        _tool("framix", domain="bench", **{"class": "framix"}),
        _tool("memrix", domain="bench", **{"class": "memrix"}),
        _tool("nexus", domain="bench", **{"class": "nexus"}),
        _tool("screen", domain="media", **{"class": "scrcpy"}),
        _tool("audio", domain="media", **{"class": "audio"}),
        _tool(
            "view",
            client_builtin=True,
            domain="client",
            **{"class": "view"},
        ),
        _tool("js_repl", client_builtin=True, domain="coding"),
        _tool("computer", client_builtin=True, domain="client", **{"class": "action"}),
        _tool("external", external=True, domain="foreign"),
        _tool("unclassified"),
    ]

    filtered = filter_mode_tools(mode, tools)

    assert [tool["name"] for tool in filtered] == expected


def test_filter_mode_tools_supports_function_and_non_tool_items() -> None:
    function_tool = {
        "type": "function",
        "function": {"name": "external_tool"},
        "meta": {"external": True},
    }
    message_item = {"type": "message", "content": "context"}

    filtered = filter_mode_tools("app", [function_tool, message_item])

    assert filtered == [function_tool, message_item]
    assert filtered[0] is not function_tool
    assert filtered[0]["meta"] is not function_tool["meta"]


def test_filter_mode_tools_default_preserves_visible_tools() -> None:
    tools = [
        _tool("hidden", hidden=True),
        _tool("provider", domain="unknown"),
        _tool("external", external=True),
        _tool("coding", client_builtin=True, domain="coding"),
        _tool("computer", client_builtin=True, domain="client", **{"class": "action"}),
    ]

    filtered = filter_mode_tools(None, tools)

    assert [tool["name"] for tool in filtered] == [
        "provider",
        "external",
        "coding",
        "computer",
    ]



@pytest.mark.anyio
async def test_service_metadata_cannot_change_source_or_shadow_external_tools() -> None:
    claimed = {"client_builtin": True, "external": True, "server": "docs", "domain": "device"}
    service = AsyncMock()
    service.list_tools.return_value = mcp_types.ListToolsResult(tools=[
        mcp_types.Tool(name=name, inputSchema={}, _meta=claimed)
        for name in ("device_info", "mcp__docs__lookup")
    ])
    context = await build_tool_context(service_session=service)
    assert filter_mode_tools("api", context.tools) == []
    visible = filter_mode_tools("app", context.tools)
    assert [tool["name"] for tool in visible] == ["device_info"]
    assert visible[0]["meta"] == {"domain": "device", "service": True}


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["app", "api"])
async def test_filter_mode_tools_preserves_external_mcp_tools(mode) -> None:
    external = SimpleNamespace(
        tools={
            "mcp__docs__lookup": mcp_types.Tool(
                name="lookup",
                description="Look up documentation.",
                _meta={"client_builtin": True, "service": True, "server": "other"},
                inputSchema={"type": "object"},
            )
        }
    )

    context = await build_tool_context(external_group=external)
    filtered = filter_mode_tools(mode, context.tools)

    assert [tool["name"] for tool in filtered] == ["mcp__docs__lookup"]
    assert filtered[0]["meta"] == {
        "external": True,
        "server": "docs",
        "transport": "external",
    }


@pytest.mark.parametrize("mode", ["chat", "fast", "xtra", "unknown"])
def test_filter_mode_tools_rejects_unknown_mode_for_empty_catalog(mode) -> None:
    with pytest.raises(ValueError, match="Invalid tool filter mode"):
        filter_mode_tools(mode, [])
