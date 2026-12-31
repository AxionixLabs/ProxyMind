# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import dataclass

from agent.application.views.tool_display import (
    ToolDisplayKind,
    tool_display_spec,
)
from agent.application.views.tools import (
    GenericToolResultView,
    NativeToolResultView,
    ToolStartView,
)
from agent.ports.presentation import (
    StyledBlock,
    TextSpan,
    TextStyle,
)
from frontends.terminal.highlighting import SyntaxTheme
from frontends.terminal.text_layout import clip_display_text
from frontends.terminal.styles import (
    ACTION_TOOL_CALL_STYLE,
    PREVIEW_STYLE,
    UNCONFIRMED_DOT_STYLE,
    WAITING_DOT_STYLE,
    TraceGlyph,
    trace_glyph,
    clip_trace_title,
)
from frontends.terminal.text import sanitize_terminal_line
from .tool import (
    render_generic_tool_result_raw_text,
    render_generic_tool_result_transcript_view,
    render_generic_tool_result_view,
    render_native_tool_result_raw_text,
    render_native_tool_result_transcript_view,
    render_native_tool_result_view,
    render_tool_start_raw_text,
    render_tool_start_transcript_view,
    render_tool_start_view,
)


@dataclass(frozen=True, slots=True)
class ToolCallSnapshot:
    """保存单笔调用的展示快照；观察结束不代表工具已停止或执行失败。"""

    view: ToolStartView | GenericToolResultView | NativeToolResultView
    observation_ended: typing.Literal["interrupted", "unconfirmed", "background"] | None = None
    awaiting_result: bool = False
    progress: str = ""

    @property
    def pending(self) -> bool:
        """返回当前调用是否仍在等待结果。"""
        return isinstance(self.view, ToolStartView) and self.observation_ended is None

    @property
    def javascript_status(self) -> str:
        """交接动态尾部不改变脚本执行状态，停止观察也不推断脚本失败。"""
        if self.observation_ended == "interrupted":
            return "Interrupted · Result unconfirmed"
        return "Result unconfirmed" if self.observation_ended else "Running"

    @property
    def observation_suffix(self) -> str:
        """完整记录和原文使用相同的观察状态。"""
        if self.observation_ended is None:
            return ""
        if self.observation_ended == "background":
            return "\nStarted in background · /ps to view"
        return f"\n{self.observation_ended}: result unconfirmed"


def render_call_snapshot(
    snapshot: ToolCallSnapshot,
    *,
    terminal_width: int,
    measure_width: typing.Callable[[str], int],
    syntax_theme: SyntaxTheme = SyntaxTheme.ANSI,
) -> StyledBlock:
    """渲染同一位置的开始、结果或观察结束摘要。"""
    view = snapshot.view
    if isinstance(view, ToolStartView) and tool_display_spec(view.name).kind is ToolDisplayKind.JAVASCRIPT:
        return render_tool_start_view(
            view, terminal_width=terminal_width, measure_width=measure_width, syntax_theme=syntax_theme,
            javascript_status=snapshot.javascript_status,
        )
    if snapshot.observation_ended == "background" and isinstance(view, ToolStartView):
        command = sanitize_terminal_line(render_tool_start_raw_text(view), measure_width=measure_width)
        marker = trace_glyph(TraceGlyph.DETACHED, monochrome=syntax_theme is SyntaxTheme.NONE)
        title = clip_trace_title(
            f"{marker} Started in background · {command}", width=terminal_width, measure_width=measure_width,
        )
        return StyledBlock(plain_text=title, spans=(TextSpan(title, PREVIEW_STYLE),))
    if snapshot.observation_ended is not None:
        action = "Interrupted" if snapshot.observation_ended == "interrupted" else "Unconfirmed"
        name = sanitize_terminal_line(view.name, measure_width=measure_width)
        marker = trace_glyph(TraceGlyph.UNCONFIRMED, monochrome=syntax_theme is SyntaxTheme.NONE)
        title = clip_trace_title(
            f"{marker} {action} {name}", width=terminal_width, measure_width=measure_width,
        )
        detail = clip_display_text("  └ Result unconfirmed", width=terminal_width, measure_width=measure_width)
        return StyledBlock(plain_text=f"{title}\n{detail}", spans=(
            TextSpan(title[:1], UNCONFIRMED_DOT_STYLE),
            TextSpan(title[1:2], TextStyle()),
            TextSpan(title[2:2 + len(action)], ACTION_TOOL_CALL_STYLE),
            TextSpan(title[2 + len(action):], TextStyle()),
            TextSpan(f"\n{detail}", TextStyle(dim=True)),
        ))
    if isinstance(view, ToolStartView):
        if snapshot.awaiting_result:
            name = sanitize_terminal_line(view.name, measure_width=measure_width)
            marker = trace_glyph(TraceGlyph.WAITING, monochrome=syntax_theme is SyntaxTheme.NONE)
            title = clip_trace_title(
                f"{marker} Awaiting result {name}",
                width=terminal_width, measure_width=measure_width,
            )
            return StyledBlock(
                plain_text=title,
                spans=(
                    TextSpan(title[:1], WAITING_DOT_STYLE),
                    TextSpan(title[1:], PREVIEW_STYLE),
                ),
                preserve_spans=True,
            )
        start = render_tool_start_view(
            view, terminal_width=terminal_width, measure_width=measure_width, syntax_theme=syntax_theme,
        )
        if not snapshot.progress:
            return start
        line = sanitize_terminal_line(snapshot.progress, measure_width=measure_width)
        if not line:
            return start
        detail = clip_display_text(f"  └ {line}", width=terminal_width, measure_width=measure_width)
        return StyledBlock(
            plain_text=f"{start.plain_text}\n{detail}",
            spans=(*start.spans, TextSpan(f"\n{detail}", PREVIEW_STYLE)),
        )
    if isinstance(view, NativeToolResultView):
        block, = render_native_tool_result_view(
            view, terminal_width=terminal_width, measure_width=measure_width, syntax_theme=syntax_theme,
        )
        return block
    return render_generic_tool_result_view(
        view, terminal_width=terminal_width, measure_width=measure_width, syntax_theme=syntax_theme,
    )


def call_transcript(snapshot: ToolCallSnapshot) -> str:
    """保留完整参数和结果，并标明未取得结果的观察终态。"""
    view = snapshot.view
    if isinstance(view, ToolStartView) and tool_display_spec(view.name).kind is ToolDisplayKind.JAVASCRIPT:
        return render_tool_start_transcript_view(view, javascript_status=snapshot.javascript_status).plain_text
    if isinstance(view, NativeToolResultView):
        command, = render_native_tool_result_transcript_view(view)
        return command.plain_text
    block = (
        render_tool_start_transcript_view(view)
        if isinstance(view, ToolStartView)
        else render_generic_tool_result_transcript_view(view)
    )
    return block.plain_text + snapshot.observation_suffix


def call_raw_text(snapshot: ToolCallSnapshot) -> str:
    """返回同一调用可复制的完整内容。"""
    view = snapshot.view
    if isinstance(view, NativeToolResultView):
        raw, = render_native_tool_result_raw_text(view)
        return raw
    raw = render_tool_start_raw_text(view) if isinstance(view, ToolStartView) else render_generic_tool_result_raw_text(view)
    return raw + snapshot.observation_suffix


if __name__ == '__main__':
    pass
