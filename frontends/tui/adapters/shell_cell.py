# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import shutil
import time
import typing
from dataclasses import replace
from functools import partial

from prompt_toolkit.utils import get_cwidth

from frontends.terminal.capabilities import (
    DEGRADED_TERMINAL_CAPABILITIES,
    TerminalCapabilities,
)
from frontends.terminal.formatting import format_elapsed
from frontends.terminal.color_support import TerminalColorLevel
from frontends.terminal.highlighting import resolve_syntax_theme
from frontends.terminal.shell_cell import (
    ShellCellState,
    ShellExecutionView,
    ShellRowKind,
    layout_shell_cell,
    project_shell_execution,
    shell_result_glyph,
)
from ..core.models import FragmentBlock
from ..core.status_frames import (
    ACTIVITY_BREATH_EXECUTION_SECONDS,
    activity_breathing_fragment,
)
from frontends.terminal.text_layout import clip_display_text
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
    return _render_shell_view(
        view, width, terminal_capabilities=terminal_capabilities, animated=animated,
    )


def shell_history_renderer(
    snapshot: dict[str, object],
    *,
    terminal_capabilities: TerminalCapabilities,
    detached: bool = False,
) -> typing.Callable[[int], FragmentBlock]:
    """冻结历史展示投影；尺寸变化时从原始逻辑行重新布局。"""
    view = project_shell_execution(
        snapshot, running=None if detached else False, detached=detached,
    )
    return partial(
        _render_shell_view, view,
        terminal_capabilities=terminal_capabilities,
    )


def _render_shell_view(
    view: ShellExecutionView,
    width: int,
    *,
    terminal_capabilities: TerminalCapabilities,
    animated: bool = False,
) -> FragmentBlock:
    """使用当前宽度渲染已冻结的展示投影，不读取历史会话。"""
    layout = layout_shell_cell(
        view, terminal_width=max(1, width), measure_width=get_cwidth,
        syntax_theme=resolve_syntax_theme(terminal_capabilities),
    )

    if layout.state is ShellCellState.RUNNING and animated:
        dot_style, dot_glyph = activity_breathing_fragment(
            time.perf_counter() / ACTIVITY_BREATH_EXECUTION_SECONDS,
            color_level=terminal_capabilities.color_support.render_level,
        )
    else:
        dot_style = _MARKER_STYLES[layout.state]
        dot_glyph = shell_result_glyph(
            layout.state,
            monochrome=terminal_capabilities.color_support.render_level is TerminalColorLevel.NONE,
        )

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
        ])
        if row.spans:
            fragments.extend(
                (prompt_style(span.style) or _ROW_STYLES[row.kind], span.text)
                for span in row.spans
            )
        else:
            fragments.append((_ROW_STYLES[row.kind], row.text))

    fragments.extend(
        (prompt_style(span.style), span.text) for span in layout.receipt_spans
    )
    return FragmentBlock(tuple(fragments))



class ShellLiveMotion:
    """每个前台会话独立持有静态布局和活动帧，不持有进程状态。"""

    def __init__(self, terminal_capabilities: TerminalCapabilities) -> None:
        """初始化会话独占的帧缓存和单调计时采样。"""
        self._capabilities = terminal_capabilities
        self._snapshot: dict[str, object] | None = None
        self._width = 0
        self._base: FragmentBlock | None = None
        self._published: FragmentBlock | None = None
        self._frame_key: tuple[tuple[str, str], str] | None = None
        self._started_at: float | None = None
        self._sample_at = 0.0
        self._sample_ms: int | None = None
        self._shown_seconds = 0

    def frame(
        self,
        snapshot: dict[str, object],
        *,
        terminal_width: int,
        now: float,
    ) -> FragmentBlock | None:
        """只在快照或宽度变化时重建正文；相同动画帧不再发布。"""
        width = max(1, terminal_width)
        if self._started_at is None:
            self._started_at = now

        changed = snapshot is not self._snapshot
        if changed:
            self._snapshot = snapshot
            elapsed = snapshot.get("elapsed_ms")
            if type(elapsed) is int and elapsed >= 0:
                self._sample_ms = elapsed
                self._sample_at = now

        if changed or width != self._width or self._base is None:
            self._width = width
            self._base = exec_session_user_shell_block(
                snapshot,
                terminal_width=width,
                terminal_capabilities=self._capabilities,
            )
            self._frame_key = None

        base = self._base
        if (
            snapshot.get("ok") is False
            or str(snapshot.get("status") or "").strip() == "exited"
            or snapshot.get("background") is True
        ):
            result = base
        else:
            marker = activity_breathing_fragment(
                max(0.0, now - self._started_at) / ACTIVITY_BREATH_EXECUTION_SECONDS,
                color_level=self._capabilities.color_support.render_level,
            )
            timer = self._timer(now, width)
            key = (marker, timer)
            if key == self._frame_key:
                return None
            self._frame_key = key
            fragments = (marker, *base.fragments[1:])
            if timer:
                fragments += (("class:terminal.secondary", timer),)
            result = replace(base, fragments=fragments)

        if result == self._published:
            return None
        self._published = result
        return result

    @property
    def published_block(self) -> FragmentBlock:
        """返回本会话最近发布的画面，以更新仅发生变化的完整记录。"""
        if self._published is None:
            raise RuntimeError("Shell frame has not been initialized")
        return self._published

    def _timer(self, now: float, width: int) -> str:
        """用权威耗时样本和单调时钟生成秒级运行计时。"""
        text = "Running"
        if self._sample_ms is not None:
            elapsed_ms = self._sample_ms + int(
                max(0.0, now - self._sample_at) * 1000
            )
            self._shown_seconds = max(self._shown_seconds, elapsed_ms // 1000)
            text += f" · {format_elapsed(float(self._shown_seconds))}"
        gutter = min(4, width - 1)
        label = clip_display_text(
            text,
            width=width - gutter,
            measure_width=get_cwidth,
        )
        return "\n" + " " * gutter + label if label else ""


if __name__ == '__main__':
    pass
