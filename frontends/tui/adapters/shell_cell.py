# -*- coding: utf-8 -*-
# Notes: ==== Mind™ ====

import shutil
import time

from prompt_toolkit.utils import get_cwidth

from frontends.terminal.capabilities import (
    DEGRADED_TERMINAL_CAPABILITIES,
    TerminalCapabilities,
)
from frontends.terminal.highlighting import resolve_syntax_theme
from frontends.terminal.shell_cell import (
    ShellCellState,
    ShellRowKind,
    layout_shell_cell,
    project_shell_execution,
)
from ..core.models import FragmentBlock
from ..core.status_frames import status_indicator_fragment
from ..core.styles import prompt_style

_MARKER_STYLES = {
    ShellCellState.RUNNING: "class:shell.title.dot.running",
    ShellCellState.SUCCEEDED: "class:shell.title.dot.success",
    ShellCellState.FAILED: "class:shell.title.dot.failure",
    ShellCellState.INTERRUPTED: "class:terminal.attention",
    ShellCellState.TIMED_OUT: "class:terminal.attention",
    ShellCellState.DETACHED: "class:terminal.accent",
    ShellCellState.UNKNOWN: "class:shell.title.dot",
}

_ROW_STYLES = {
    ShellRowKind.OUTPUT: "class:shell.stdout",
    ShellRowKind.DIAGNOSTIC: "class:terminal.failure",
    ShellRowKind.PLACEHOLDER: "class:terminal.secondary",
    ShellRowKind.OMITTED: "class:terminal.secondary",
}


def exec_session_user_shell_block(
    snapshot: object,
    *,
    terminal_width: int | None = None,
    running: bool | None = None,
    animated: bool = False,
    detached: bool = False,
    terminal_capabilities: TerminalCapabilities = DEGRADED_TERMINAL_CAPABILITIES,
) -> FragmentBlock:
    """将共享 Shell 执行布局映射为 TUI 样式片段。"""
    width = (
        terminal_width
        if isinstance(terminal_width, int) and terminal_width > 0
        else shutil.get_terminal_size(fallback=(100, 24)).columns
    )
    view = project_shell_execution(
        snapshot if isinstance(snapshot, dict) else {},
        running=running, detached=detached,
    )
    layout = layout_shell_cell(
        view, terminal_width=width, measure_width=get_cwidth,
        syntax_theme=resolve_syntax_theme(terminal_capabilities),
    )

    if layout.state is ShellCellState.RUNNING and animated:
        dot_style, dot_glyph = status_indicator_fragment(
            time.perf_counter(), family="wait", animated=True,
        )
    else:
        dot_style = _MARKER_STYLES[layout.state]
        dot_glyph = "•"

    fragments: list[tuple[str, str]] = [(dot_style, dot_glyph)]
    if layout.action:
        fragments.extend([
            ("", " "),
            ("class:shell.title.action", layout.action),
        ])
    if layout.command_spans:
        fragments.append(("", " "))
        fragments.extend(
            (prompt_style(span.style), span.text)
            for span in layout.command_spans
        )

    first_output_line = True
    for row in layout.rows:
        gutter = " " * layout.gutter_width
        if first_output_line and row.kind is not ShellRowKind.OMITTED:
            if layout.gutter_width == 4:
                gutter = "  └ "
            first_output_line = False
        fragments.extend([
            ("", "\n"),
            ("class:ps.output", gutter),
            (_ROW_STYLES[row.kind], row.text),
        ])

    fragments.extend(
        (prompt_style(span.style), span.text) for span in layout.receipt_spans
    )
    return FragmentBlock(tuple(fragments))
