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
from frontends.terminal.text_layout import (
    clip_display_text,
    text_display_width,
)


class ShellCellState(str, Enum):
    """描述执行事实的展示状态，不拥有进程生命周期。"""
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    TIMED_OUT = "timed_out"
    DETACHED = "detached"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ShellReceipt:
    """保存已经观察到的结果事实，不以工具调用耗时冒充进程耗时。"""
    state: ShellCellState
    exit_code: int | None = None
    elapsed_ms: int | None = None
    tool_cost_ms: int | None = None


def project_shell_receipt(
    snapshot: Mapping[str, object],
    *,
    running: bool,
    tool_ok: bool | None = None,
    tool_cost_ms: int | None = None,
) -> ShellReceipt:
    """根据内核命令事件和工具结果生成展示回执。"""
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
            if snapshot.get("background") is True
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


if __name__ == '__main__':
    pass
