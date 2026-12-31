# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest
from prompt_toolkit.utils import get_cwidth

from agent.domain.mcp_authorization import McpAuthorizationStatus
from agent.ports.mcp_runtime import McpServiceSnapshot
from frontends.tui.features.tools import (
    print_available_tools,
    render_tools_summary,
)


@pytest.mark.parametrize("width", [32, 80, 120])
def test_zero_tool_and_failed_services_use_runtime_authentication_and_wrap_hints(width):
    application = SimpleNamespace(emit=Mock())
    services = (
        McpServiceSnapshot("empty", "mcp__empty__", True, "ready", "streamable_http",
            authorization=McpAuthorizationStatus("anonymous", "missing", "accepted", 0)),
        McpServiceSnapshot("raw failure", "mcp__failed__", True, "failed", "streamable_http",
            authorization=McpAuthorizationStatus("not_logged_in", "missing", "rejected", 0, error="login_required")),
    )
    render_tools_summary(application=application, terminal_width=width, services=services)
    text = "".join(value for _, value in application.emit.call_args_list[0].args[0].renderable.fragments)
    compact = " ".join(text.split())
    assert "Auth: anonymous" in compact and "Auth: not_logged_in" in compact
    assert "exact server name" in compact and '"raw failure"' in compact
    assert text.count("Tools: (none)") == 2
    assert all(get_cwidth(line) <= width for line in text.splitlines())


def test_tools_summary_uses_only_observed_services_without_starting_discovery():
    application = SimpleNamespace(emit=Mock(), viewport=SimpleNamespace(width=120))
    owner = SimpleNamespace(
        observed_services=(
            McpServiceSnapshot("Sky", "mcp__sky__", True, "ready", "stdio", tools=("cua_repl_js",)),
            McpServiceSnapshot("Mobile", "mcp__helix__", True, "ready", "stdio", tools=("inspect",)),
        ),
        control=AsyncMock(),
    )
    host = SimpleNamespace(
        frontend=SimpleNamespace(application=application),
        execution=SimpleNamespace(external_mcp=owner),
    )
    print_available_tools(host)

    owner.control.assert_not_awaited()
    summary, gap = [call.args[0] for call in application.emit.call_args_list]
    assert summary.type == "tui.tools.summary" and gap.type == "tui.gap"
    text = "".join(value for _, value in summary.renderable.fragments)
    assert "MCP tools" in text
    assert "Sky" in text and "Mobile" in text
    assert "Tools: cua_repl_js" in text and "Tools: inspect" in text
    assert "mcp__" not in text and "Native" not in text


def test_empty_catalog_explains_discovery_without_inventing_tools():
    application = SimpleNamespace(emit=Mock())
    render_tools_summary(application=application, services=(), terminal_width=80)
    text = "".join(value for _, value in application.emit.call_args_list[0].args[0].renderable.fragments)
    assert "Tools appear after the kernel discovers MCP services." in text


def test_tools_summary_wraps_tool_names_with_hanging_indent():
    application = SimpleNamespace(emit=Mock())
    service = McpServiceSnapshot(
        "playwright", "mcp__playwright__", True, "ready", "stdio",
        tools=("browser_click", "browser_close", "browser_console_messages"),
    )
    render_tools_summary(application=application, services=(service,), terminal_width=40)
    text = "".join(value for _, value in application.emit.call_args_list[0].args[0].renderable.fragments)
    assert "    • Tools: browser_click," in text
    assert "      browser_close," in text
    assert "      browser_console_messages" in text
