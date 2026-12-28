# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from agent.ports.presentation import (
    TextSpan,
    TextStyle,
)
from frontends.terminal.formatting import format_duration_ms
from frontends.terminal.highlighting import SyntaxTheme
from frontends.terminal.styles import (
    ERROR_DOT_STYLE,
    SUCCESS_DOT_STYLE,
    TOOL_CALLING_DOT_STYLE,
    UNCONFIRMED_DOT_STYLE,
    WAITING_DOT_STYLE,
    TraceGlyph,
    trace_glyph,
)
from frontends.terminal.semantic_styles import (
    TerminalSemanticRole,
    semantic_text_style,
)
from frontends.terminal.shell_output import (
    ShellOutputFormat,
    detect_shell_output,
    project_output_row_parts,
)
from frontends.terminal.text import (
    sanitize_terminal_line,
    sanitize_terminal_text,
)
from frontends.terminal.text_layout import (
    clip_display_text,
    text_display_width,
    wrap_display_text,
)
from frontends.terminal.traces.command_parts import (
    ShellDialect,
    render_command_parts,
    shell_dialect_from_snapshot,
)

SHELL_VISIBLE_OUTPUT_LINES = 50
SHELL_TRANSCRIPT_HINT = "ctrl + t to view transcript"


class ShellCellState(str, Enum):
    """描述执行事实的展示状态，不拥有进程生命周期。"""
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    TIMED_OUT = "timed_out"
    DETACHED = "detached"
    UNKNOWN = "unknown"


class ShellRowKind(str, Enum):
    """描述正文行的语义角色。"""
    OUTPUT = "output"
    DIAGNOSTIC = "diagnostic"
    PLACEHOLDER = "placeholder"
    OMITTED = "omitted"


@dataclass(frozen=True, slots=True)
class ShellReceipt:
    """保存已经观察到的结果事实，不以工具调用耗时冒充进程耗时。"""
    state: ShellCellState
    exit_code: int | None = None
    elapsed_ms: int | None = None
    tool_cost_ms: int | None = None


@dataclass(frozen=True, slots=True)
class ShellExecutionView:
    """保存只读执行投影，原始记录仍由进程会话持有。"""
    command: str
    state: ShellCellState
    output_lines: tuple[str, ...]
    dropped_lines: int = 0
    diagnostic: str | None = None
    dialect: ShellDialect = ShellDialect.AUTO
    receipt: ShellReceipt | None = None


@dataclass(frozen=True, slots=True)
class ShellOutputRow:
    """保存一条有界显示行及其语义。"""
    text: str
    kind: ShellRowKind = ShellRowKind.OUTPUT
    spans: tuple[TextSpan, ...] = ()


@dataclass(frozen=True, slots=True)
class ShellCellLayout:
    """与前端工具包无关的执行单元布局。"""
    state: ShellCellState
    action: str
    command_spans: tuple[TextSpan, ...]
    rows: tuple[ShellOutputRow, ...]
    omitted_lines: int
    gutter_width: int
    receipt_spans: tuple[TextSpan, ...] = ()


def project_shell_execution(
    snapshot: Mapping[str, object],
    *,
    running: bool | None = None,
    detached: bool = False,
) -> ShellExecutionView:
    """把会话快照收窄为展示模型，不推断缺失的成功回执。"""
    snapshot_failed = snapshot.get("ok") is False
    status = str(snapshot.get("status") or "").strip()
    receipt = project_shell_receipt(
        snapshot,
        running=running if running is not None else status != "exited",
        detached=detached,
    )
    diagnostic = (
        sanitize_terminal_line(snapshot.get("reason") or "snapshot_failed")
        if snapshot_failed else None
    )

    raw_lines = snapshot.get("output_lines")
    if isinstance(raw_lines, list) and raw_lines:
        lines = tuple(str(line) for line in raw_lines)
    else:
        lines = tuple(str(snapshot.get("output") or "").splitlines())

    dropped = snapshot.get("output_lines_dropped")
    return ShellExecutionView(
        command=str(snapshot.get("command") or "command"),
        state=receipt.state,
        output_lines=lines,
        dropped_lines=max(0, dropped) if type(dropped) is int else 0,
        diagnostic=diagnostic,
        dialect=shell_dialect_from_snapshot(snapshot),
        receipt=receipt,
    )


def project_shell_receipt(
    snapshot: Mapping[str, object],
    *,
    running: bool,
    detached: bool = False,
    tool_ok: bool | None = None,
    tool_cost_ms: int | None = None,
) -> ShellReceipt:
    """将手动会话和工具结果的权威字段投影为同一展示回执。"""
    raw_code = snapshot.get("exit_code")
    code = raw_code if type(raw_code) is int else None
    raw_elapsed = snapshot.get("elapsed_ms")
    elapsed = raw_elapsed if type(raw_elapsed) is int and raw_elapsed >= 0 else None
    if not running and snapshot.get("termination_reason") in ("expired", "idle"):
        state = ShellCellState.TIMED_OUT
    elif not running and code in (130, -2):
        state = ShellCellState.INTERRUPTED
    elif snapshot.get("ok") is False or tool_ok is False:
        state = ShellCellState.FAILED
    elif running:
        state = (
            ShellCellState.DETACHED
            if detached or snapshot.get("background") is True
            else ShellCellState.RUNNING
        )
    elif code is None:
        state = ShellCellState.UNKNOWN
    elif code == 0:
        state = ShellCellState.SUCCEEDED
    else:
        state = ShellCellState.FAILED

    active = state in {ShellCellState.RUNNING, ShellCellState.DETACHED}
    return ShellReceipt(
        state=state,
        exit_code=None if active else code,
        elapsed_ms=None if active else elapsed,
        tool_cost_ms=(
            tool_cost_ms
            if not active and type(tool_cost_ms) is int and tool_cost_ms >= 0
            else None
        ),
    )


def shell_result_glyph(state: ShellCellState, *, monochrome: bool) -> str:
    """从既有进程回执映射可辨认的状态字形。"""
    glyph = {
        ShellCellState.RUNNING: TraceGlyph.ACTIVE,
        ShellCellState.SUCCEEDED: TraceGlyph.SUCCESS,
        ShellCellState.FAILED: TraceGlyph.FAILURE,
        ShellCellState.INTERRUPTED: TraceGlyph.UNCONFIRMED,
        ShellCellState.TIMED_OUT: TraceGlyph.UNCONFIRMED,
        ShellCellState.DETACHED: TraceGlyph.DETACHED,
        ShellCellState.UNKNOWN: TraceGlyph.UNKNOWN,
    }[state]
    return trace_glyph(glyph, monochrome=monochrome)


def shell_result_marker_style(state: ShellCellState) -> TextStyle:
    """从进程回执派生轨迹标记，不以工具成功代替进程成功。"""
    if state is ShellCellState.RUNNING:
        return TOOL_CALLING_DOT_STYLE
    if state is ShellCellState.SUCCEEDED:
        return SUCCESS_DOT_STYLE
    if state is ShellCellState.FAILED:
        return ERROR_DOT_STYLE
    if state in {ShellCellState.INTERRUPTED, ShellCellState.TIMED_OUT}:
        return UNCONFIRMED_DOT_STYLE
    if state is ShellCellState.DETACHED:
        return semantic_text_style(TerminalSemanticRole.ACCENT)
    return WAITING_DOT_STYLE


_RECEIPT_LABELS = {
    ShellCellState.SUCCEEDED: ("✓ Completed", TerminalSemanticRole.SUCCESS),
    ShellCellState.FAILED: ("× Failed", TerminalSemanticRole.FAILURE),
    ShellCellState.INTERRUPTED: ("! Interrupted", TerminalSemanticRole.ATTENTION),
    ShellCellState.TIMED_OUT: ("! Timed out", TerminalSemanticRole.ATTENTION),
    ShellCellState.DETACHED: ("↗ Detached", TerminalSemanticRole.ACCENT),
    ShellCellState.UNKNOWN: ("? Exit unknown", TerminalSemanticRole.SECONDARY),
}


def shell_receipt_spans(
    receipt: ShellReceipt,
    *,
    terminal_width: int,
    measure_width: typing.Callable[[str], int] = text_display_width,
    gutter_width: int = 4,
) -> tuple[TextSpan, ...]:
    """生成无背景、单行、有界的回执；缺失信息不补造。"""
    if receipt.state is ShellCellState.RUNNING:
        return ()
    width = max(1, terminal_width)
    gutter = min(max(0, gutter_width), width - 1)
    available = width - gutter
    label, role = _RECEIPT_LABELS[receipt.state]
    label_style = semantic_text_style(role, bold=True)
    meta_style = semantic_text_style(TerminalSemanticRole.SECONDARY)
    code_text = (
        f"exit {receipt.exit_code}" if receipt.exit_code is not None else ""
    )
    # 极窄窗口优先保留明确退出码，再保留状态和耗时。
    if code_text and measure_width(label + " · " + code_text) > available:
        label = code_text
        code_text = ""
    label = clip_display_text(label, width=available, measure_width=measure_width)
    spans = [TextSpan(label, label_style)]
    used = measure_width(label)
    metadata = [code_text]
    if receipt.elapsed_ms is not None:
        metadata.append(format_duration_ms(receipt.elapsed_ms))
    elif receipt.tool_cost_ms is not None:
        metadata.append(f"tool {format_duration_ms(receipt.tool_cost_ms)}")
    for item in metadata:
        if not item:
            continue
        text = f" · {item}"
        if used + measure_width(text) <= available:
            spans.append(TextSpan(text, meta_style))
            used += measure_width(text)
    return (TextSpan("\n" + " " * gutter), *spans)


def layout_shell_cell(
    view: ShellExecutionView,
    *,
    terminal_width: int,
    measure_width: typing.Callable[[str], int] = text_display_width,
    row_limit: int = SHELL_VISIBLE_OUTPUT_LINES,
    syntax_theme: SyntaxTheme = SyntaxTheme.ANSI,
) -> ShellCellLayout:
    """生成有界命令和正文布局，不读取终端、时钟或运行状态。"""
    width = max(1, terminal_width)
    limit = max(1, row_limit)
    gutter_width = min(4, width - 1)
    body_width = width - gutter_width
    action = (
        "Running"
        if view.state in {ShellCellState.RUNNING, ShellCellState.DETACHED}
        else "You ran"
    )
    action = clip_display_text(
        action, width=max(0, width - 2), measure_width=measure_width,
    )
    command = clip_display_text(
        sanitize_terminal_text(view.command).replace("\n", " ").strip(),
        width=max(0, width - measure_width(f"• {action} ")),
        measure_width=measure_width,
    )

    if view.diagnostic is not None:
        text = f"■ {view.diagnostic}"
        rows = tuple(
            ShellOutputRow(line, ShellRowKind.DIAGNOSTIC)
            for line in wrap_display_text(
                text, width=body_width, measure_width=measure_width,
                max_rows=limit,
            )
        )
        omitted = 0
    else:
        rows, omitted = _output_rows(
            view, width=body_width, limit=limit, measure_width=measure_width,
            syntax_theme=syntax_theme,
        )

    return ShellCellLayout(
        state=view.state,
        action=action,
        command_spans=tuple(render_command_parts(
            command, dialect=view.dialect, theme=syntax_theme,
        )),
        rows=rows,
        omitted_lines=omitted,
        gutter_width=gutter_width,
        receipt_spans=(
            shell_receipt_spans(
                view.receipt, terminal_width=width,
                measure_width=measure_width, gutter_width=gutter_width,
            ) if view.receipt is not None else ()
        ),
    )


def _output_rows(
    view: ShellExecutionView,
    *,
    width: int,
    limit: int,
    measure_width: typing.Callable[[str], int],
    syntax_theme: SyntaxTheme,
) -> tuple[tuple[ShellOutputRow, ...], int]:
    """保留首尾完整逻辑行，省略提示同样占用显示行预算。"""
    def wrap(line: str) -> tuple[str, ...]:
        return wrap_display_text(
            sanitize_terminal_text(line).replace("\n", " "),
            width=width, measure_width=measure_width, max_rows=limit + 1,
        )

    def marker(count: int, budget: int) -> tuple[str, ...]:
        full = f"… +{count} lines ({SHELL_TRANSCRIPT_HINT})"
        compact = f"… +{count} lines"
        for text in (full, compact, "…"):
            rows = wrap(text)
            if len(rows) <= budget:
                return rows
        return ("…",)

    lines = view.output_lines
    total = len(lines) + view.dropped_lines
    if not total:
        text = (
            "(waiting for output)"
            if view.state in {ShellCellState.RUNNING, ShellCellState.DETACHED}
            else "(no output)"
        )
        return tuple(
            ShellOutputRow(line, ShellRowKind.PLACEHOLDER)
            for line in wrap(text)[:limit]
        ), 0

    head_count = min(limit, len(lines))
    tail_count = min(limit, len(lines) - head_count)
    selected = lines[:head_count] + (lines[-tail_count:] if tail_count else ())
    output_format = (
        detect_shell_output(lines)
        if not view.dropped_lines else ShellOutputFormat.TEXT
    )
    entries = tuple(
        _styled_output_entry(
            line, width=width, limit=limit, measure_width=measure_width,
            output_format=output_format, syntax_theme=syntax_theme,
        ) for line in selected
    )
    all_rows = sum(len(entry) for entry in entries)
    if total == len(entries) and all_rows <= limit:
        return tuple(row for entry in entries for row in entry), 0

    # 先按最大省略数保留提示空间，避免位数变化突破行预算。
    reserve = len(marker(total, limit))
    available = max(0, limit - reserve)
    if all_rows <= available:
        head = entries[:head_count]
        tail = entries[head_count:]
    else:
        head = _take_entries(entries, available // 2)
        tail = tuple(reversed(_take_entries(
            tuple(reversed(entries[len(head):])),
            available - available // 2,
        )))

    omitted = total - len(head) - len(tail)
    rows = (
        *(row for entry in head for row in entry),
        *(ShellOutputRow(line, ShellRowKind.OMITTED) for line in marker(omitted, reserve)),
        *(row for entry in tail for row in entry),
    )
    return rows, omitted


def _styled_output_entry(
    source: str,
    *,
    width: int,
    limit: int,
    measure_width: typing.Callable[[str], int],
    output_format: ShellOutputFormat,
    syntax_theme: SyntaxTheme,
) -> tuple[ShellOutputRow, ...]:
    """先识别逻辑行，再沿现有有界折行投影样式。"""
    text = sanitize_terminal_text(source).replace("\n", " ")
    rows = wrap_display_text(
        text, width=width, measure_width=measure_width, max_rows=limit + 1,
    )
    base = TextStyle()
    styled = project_output_row_parts(
        text, rows, output_format=output_format, theme=syntax_theme,
        base_style=base,
    )
    return tuple(
        ShellOutputRow(row, spans=parts if any(p.style != base for p in parts) else ())
        for row, parts in zip(rows, styled, strict=True)
    )


def _take_entries(
    entries: tuple[tuple[ShellOutputRow, ...], ...],
    budget: int,
) -> tuple[tuple[ShellOutputRow, ...], ...]:
    """在显示行预算内获取连续且完整的逻辑行。"""
    kept: list[tuple[ShellOutputRow, ...]] = []
    for entry in entries:
        if len(entry) > budget:
            break
        kept.append(entry)
        budget -= len(entry)
    return tuple(kept)


if __name__ == '__main__':
    pass
