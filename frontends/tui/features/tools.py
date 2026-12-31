# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from prompt_toolkit.utils import get_cwidth

from agent.ports.mcp_runtime import McpServiceSnapshot
from agent.ports.presentation import (
    ApplicationSink,
    ApplicationView,
    TextSpan,
    TextStyle,
)
from frontends.terminal.mcp_authorization import authorization_fields
from frontends.terminal.text import sanitize_terminal_line
from frontends.terminal.text_layout import layout_styled_line
from ..core.styles import (
    COMMAND_STYLE,
    fragment_block,
)

if typing.TYPE_CHECKING:
    from ..application import TuiApplicationHost


GROUP_DISPLAY_LIMIT = 64
TOOLS_TEXT_STYLE = TextStyle()


def _tool_name_lines(
    names: list[str],
    *,
    terminal_width: int,
    limit: int
) -> list[str]:
    """把工具名按终端宽度转换为带悬挂缩进的文本行。"""
    visible_names = names[:max(0, int(limit))]
    if not visible_names:
        return ["    • Tools: (none)"]

    first_prefix: str = "    • Tools: "
    continuation_prefix: str = "      "
    lines: list[str] = []
    current_prefix: str = first_prefix
    current_names: list[str] = []

    for index, name in enumerate(visible_names):

        suffix = "," if index < len(visible_names) - 1 else ""
        token = f"{name}{suffix}"
        candidate = f"{current_prefix}{' '.join(current_names + [token])}"

        if current_names and get_cwidth(candidate) > terminal_width:
            lines.append(f"{current_prefix}{' '.join(current_names)}")
            current_prefix = continuation_prefix
            current_names = []

        current_names.append(token)

    if current_names:
        lines.append(f"{current_prefix}{' '.join(current_names)}")

    remaining = len(names) - len(visible_names)
    if remaining > 0:
        lines.append(f"{continuation_prefix}... and {remaining} more")

    return lines


def render_tools_summary(
    *,
    application: ApplicationSink,
    services: tuple[McpServiceSnapshot, ...],
    terminal_width: int,
    limit: int = GROUP_DISPLAY_LIMIT,
) -> None:
    """展示内核最近发现的 MCP 服务及其原始工具名称。"""
    width = max(1, terminal_width)
    parts = [
        TextSpan("/tools", COMMAND_STYLE),
        TextSpan("\n\n", TOOLS_TEXT_STYLE),
        TextSpan("🔌  MCP tools", TextStyle(bold=True)),
    ]
    if not services:
        parts.extend(layout_styled_line(
            [TextSpan("Tools appear after the kernel discovers MCP services.", TextStyle(italic=True))],
            first_prefix=TextSpan("\n\n  • ", TOOLS_TEXT_STYLE),
            continuation_prefix=TextSpan("    ", TOOLS_TEXT_STYLE), terminal_width=width,
        ))
    for service in services:
        parts.append(TextSpan("\n\n", TOOLS_TEXT_STYLE))
        parts.extend(layout_styled_line(
            [TextSpan(sanitize_terminal_line(service.config_key), TOOLS_TEXT_STYLE)],
            first_prefix=TextSpan("  • ", TOOLS_TEXT_STYLE),
            continuation_prefix=TextSpan("    ", TOOLS_TEXT_STYLE), terminal_width=width,
        ))
        fields = authorization_fields(service.authorization, service.config_key, service.state)
        for field, value in (("Connection", service.state), *fields, ("Transport", service.transport)):
            parts.append(TextSpan("\n", TOOLS_TEXT_STYLE))
            parts.extend(layout_styled_line(
                [TextSpan(sanitize_terminal_line(value), TOOLS_TEXT_STYLE)],
                first_prefix=TextSpan(f"    • {field}: ", TOOLS_TEXT_STYLE),
                continuation_prefix=TextSpan("      ", TOOLS_TEXT_STYLE), terminal_width=width,
            ))
        names = sorted(sanitize_terminal_line(name) for name in service.tools)
        for line in _tool_name_lines(names, terminal_width=width, limit=limit):
            parts.append(TextSpan("\n" + line, TOOLS_TEXT_STYLE))

    application.emit(ApplicationView(type="tui.tools.summary", renderable=fragment_block(*parts)))
    application.emit(ApplicationView(type="tui.gap"))


def print_available_tools(host: "TuiApplicationHost") -> None:
    """只读取内核已公布的目录，不建立会话或触发服务连接。"""
    render_tools_summary(
        application=host.frontend.application,
        terminal_width=host.frontend.application.viewport.width,
        services=host.execution.external_mcp.observed_services,
    )


if __name__ == '__main__':
    pass
