# -*- coding: utf-8 -*-
# Notes: ==== Mind™ ====

import json
import typing

from agent.application.views import (
    BatchCompletedView,
    BatchResultView,
    BatchStartView,
)
from agent.ports.presentation import (
    StyledBlock,
    TextSpan,
)
from frontends.terminal.highlighting import SyntaxTheme
from frontends.terminal.shell_output import (
    fit_structured_preview_line,
    shell_output_line_parts,
)
from frontends.terminal.text import sanitize_terminal_line
from frontends.terminal.traces.generic import render_generic_tool_result_preview
from frontends.terminal.text_layout import (
    clip_display_text,
    text_display_width,
)
from ..styles import (
    ACTION_TOOL_STYLE,
    ERROR_DOT_STYLE,
    PREVIEW_STYLE,
    PREVIEW_TEXT_STYLE,
    SUCCESS_DOT_STYLE,
    TITLE_STYLE,
    TOOL_CALLING_DOT_STYLE,
    WAITING_DOT_STYLE,
    TraceGlyph,
    trace_glyph,
    clip_trace_title,
)

_BATCH_PREVIEW_CALLS = 4
_BATCH_PREVIEW_ARGUMENTS = 3


def render_batch_start_view(
    view: BatchStartView,
    *,
    terminal_width: int | None = None,
    measure_width: typing.Callable[[str], int] | None = None
) -> StyledBlock:
    """把并行工具开始视图转换为中立展示块。"""
    title = _display_line(
        f"• Parallel tools · {len(view.calls)} calls",
        prefix="",
        terminal_width=terminal_width,
        measure_width=measure_width,
    )
    spans = [
        TextSpan(title[:1], TOOL_CALLING_DOT_STYLE),
        TextSpan(title[1:], TITLE_STYLE),
    ]

    calls = view.calls[:_BATCH_PREVIEW_CALLS]
    omitted_calls = max(0, len(view.calls) - len(calls))
    row_count = len(calls) + (1 if omitted_calls else 0)

    for index, call in enumerate(calls):

        is_last = index == row_count - 1
        branch = "└" if is_last else "├"
        detail_prefix = "    " if is_last else "  │ "
        call_prefix = f"  {branch} "

        call_name = _display_line(
            call.name,
            prefix=call_prefix,
            terminal_width=terminal_width,
            measure_width=measure_width,
        )

        spans.extend((
            TextSpan("\n"),
            TextSpan(f"  {branch}", PREVIEW_STYLE),
            TextSpan(" ", PREVIEW_STYLE),
            TextSpan(call_name, ACTION_TOOL_STYLE),
        ))

        for line_index, line in enumerate(_argument_lines(call.arguments)):
            marker = "└ " if line_index == 0 else "  "
            prefix = f"{detail_prefix}{marker}"
            display_line = _display_line(
                line,
                prefix=prefix,
                terminal_width=terminal_width,
                measure_width=measure_width,
            )
            spans.extend((
                TextSpan("\n"),
                TextSpan(prefix, PREVIEW_STYLE),
                *_argument_spans(display_line),
            ))

    if omitted_calls:
        text = f"… +{omitted_calls} tools"
        spans.extend((
            TextSpan("\n"),
            TextSpan("  └ ", PREVIEW_STYLE),
            TextSpan(text, PREVIEW_TEXT_STYLE),
        ))

    return _bounded_batch_block(
        spans, terminal_width=terminal_width, measure_width=measure_width,
    )


def render_batch_start_transcript_view(view: BatchStartView) -> StyledBlock:
    """把并行工具启动信息转换为完整记录块。"""
    lines = ["• Parallel tools"]
    last_index = len(view.calls) - 1

    for index, call in enumerate(view.calls):
        branch = "└" if index == last_index else "├"
        detail_prefix = "    " if index == last_index else "  │ "
        lines.append(f"  {branch} {call.name}")

        arguments = json.dumps(
            call.arguments,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            default=str,
        ).splitlines()

        lines.extend(f"{detail_prefix}{line}" for line in arguments)

    return StyledBlock(plain_text="\n".join(lines))


def render_batch_completed_view(
    view: BatchCompletedView,
    *,
    terminal_width: int | None = None,
    measure_width: typing.Callable[[str], int] | None = None,
    syntax_theme: SyntaxTheme = SyntaxTheme.ANSI,
) -> StyledBlock:
    """把并行工具完成视图转换为中立展示块。"""
    succeeded = sum(result.ok for result in view.results)
    failed = len(view.results) - succeeded

    glyph = TraceGlyph.UNKNOWN if not view.results else TraceGlyph.FAILURE if failed else TraceGlyph.SUCCESS
    marker = trace_glyph(glyph, monochrome=syntax_theme is SyntaxTheme.NONE)
    title = _display_line(
        f"{marker} Parallel tools completed" if view.results else f"{marker} No tool results",
        prefix="",
        terminal_width=terminal_width,
        measure_width=measure_width,
    )
    spans = [
        TextSpan(title[:1], (
            WAITING_DOT_STYLE if not view.results
            else ERROR_DOT_STYLE if failed else SUCCESS_DOT_STYLE
        )),
        TextSpan(title[1:], TITLE_STYLE),
    ]
    if view.results:
        spans.extend((
            TextSpan("\n"),
            TextSpan(f"  {succeeded} ok", SUCCESS_DOT_STYLE),
            TextSpan(" · ", PREVIEW_STYLE),
            TextSpan(f"{failed} failed", ERROR_DOT_STYLE if failed else PREVIEW_TEXT_STYLE),
        ))

    results = _visible_results(view.results)
    omitted_results = max(0, len(view.results) - len(results))
    row_count = len(results) + (1 if omitted_results else 0)

    for index, result in enumerate(results):
        is_last = index == row_count - 1
        branch = "└" if is_last else "├"
        detail_prefix = "    " if is_last else "  │ "
        status = "ok" if result.ok else "failed"
        row_prefix = f"  {branch} "
        status_suffix = f"  {status}"
        result_name = _display_line(
            result.name,
            prefix=f"{row_prefix}{status_suffix}",
            terminal_width=terminal_width,
            measure_width=measure_width,
        )
        spans.extend((
            TextSpan("\n"),
            TextSpan(f"  {branch}", PREVIEW_STYLE),
            TextSpan(" ", PREVIEW_STYLE),
            TextSpan(result_name, ACTION_TOOL_STYLE),
            TextSpan("  ", PREVIEW_STYLE),
            TextSpan(status, SUCCESS_DOT_STYLE if result.ok else ERROR_DOT_STYLE),
        ))

        preview = render_generic_tool_result_preview(
            result.text, ok=result.ok, adaptive=result.name != "view_image",
        )
        output_format = preview.shell_format
        lines = preview.screen.split("\n") if preview.screen else []
        width_of = measure_width or text_display_width
        for line_index, line in enumerate(lines):
            marker = "└ " if line_index == 0 else "  "
            prefix = f"{detail_prefix}{marker}"
            if output_format is None:
                # 共享预览已过滤控制序列；不要再次压缩正文内部空白。
                detail_spans = (TextSpan(line, PREVIEW_TEXT_STYLE),)
            else:
                # 窄窗口先释放树形装饰，再收缩摘要文案。
                if isinstance(terminal_width, int) and terminal_width > 0:
                    prefix = prefix if terminal_width >= 14 else " " * min(
                        width_of(prefix), max(0, terminal_width - 8),
                    )
                    line = fit_structured_preview_line(
                        line, output_format=output_format,
                        width=max(0, terminal_width - width_of(prefix)),
                        measure_width=width_of,
                    )
                detail_spans = shell_output_line_parts(
                    line, output_format=output_format, theme=syntax_theme,
                    base_style=PREVIEW_TEXT_STYLE,
                )
            spans.extend((
                TextSpan("\n"),
                TextSpan(prefix, PREVIEW_STYLE),
                *detail_spans,
            ))

    if omitted_results:
        hidden_failures = failed - sum(not result.ok for result in results)
        text = f"… +{omitted_results} tools"
        if hidden_failures:
            text += f" ({hidden_failures} failed)"
        spans.extend((
            TextSpan("\n"),
            TextSpan("  └ ", PREVIEW_STYLE),
            TextSpan(text, PREVIEW_TEXT_STYLE),
        ))

    return _bounded_batch_block(
        spans, terminal_width=terminal_width, measure_width=measure_width,
    )


def render_batch_completed_transcript_view(
    view: BatchCompletedView,
) -> StyledBlock:
    """把并行工具完整结果转换为记录块。"""
    lines = ["• Parallel tools completed"]
    last_index = len(view.results) - 1

    for index, result in enumerate(view.results):
        branch = "└" if index == last_index else "├"
        detail_prefix = "    " if index == last_index else "  │ "
        status = "ok" if result.ok else "failed"
        lines.append(f"  {branch} {result.name}  {status}")
        result_lines = _trim_outer_blank_lines(result.text)
        for line_index, line in enumerate(result_lines):
            marker = "└ " if line_index == 0 else "  "
            lines.append(f"{detail_prefix}{marker}{line}")

    return StyledBlock(plain_text="\n".join(lines))


def _visible_results(
    results: tuple[BatchResultView, ...],
) -> tuple[BatchResultView, ...]:
    """保留输入顺序；首屏没有失败时，用最后一个槽位保留首个失败。"""
    visible = results[:_BATCH_PREVIEW_CALLS]
    if any(not result.ok for result in visible):
        return visible
    first_failure = next(
        (result for result in results[_BATCH_PREVIEW_CALLS:] if not result.ok),
        None,
    )
    if first_failure is None:
        return visible
    return (*visible[:-1], first_failure)


def _bounded_batch_block(
    spans: list[TextSpan],
    *,
    terminal_width: int | None,
    measure_width: typing.Callable[[str], int] | None,
) -> StyledBlock:
    """统一限制整行（包括树形缩进和状态），文本与样式片段保持一致。"""
    if isinstance(terminal_width, int) and terminal_width > 0:
        width_of = measure_width or text_display_width
        bounded: list[TextSpan] = []
        row: list[TextSpan] = []
        for span in (*spans, TextSpan("\n")):
            if span.text != "\n":
                row.append(span)
                continue
            text = "".join(part.text for part in row)
            clipped = clip_display_text(text, width=terminal_width, measure_width=width_of)
            if clipped == text:
                bounded.extend(row)
            else:
                visible = clipped[:-1] if clipped.endswith("…") else clipped
                remaining = len(visible)
                for part in row:
                    if remaining <= 0:
                        break
                    size = min(remaining, len(part.text))
                    bounded.append(TextSpan(part.text[:size], part.style))
                    remaining -= size
                if clipped.endswith("…"):
                    bounded.append(TextSpan("…", PREVIEW_STYLE))
            bounded.append(span)
            row = []
        spans = bounded[:-1]
    return StyledBlock(
        plain_text="".join(span.text for span in spans),
        spans=tuple(spans),
        preserve_spans=True,
    )


def _argument_spans(line: str) -> list[TextSpan]:
    """把参数行拆成中立样式片段。"""
    key, sep, value = str(line or "").partition("=")

    if not sep:
        return [TextSpan(line, PREVIEW_TEXT_STYLE)]

    return [
        TextSpan(key, PREVIEW_STYLE),
        TextSpan(sep, PREVIEW_STYLE),
        TextSpan(value, PREVIEW_TEXT_STYLE),
    ]


def _argument_lines(arguments: dict[str, typing.Any]) -> list[str]:
    """生成紧凑的参数预览行。"""
    if not isinstance(arguments, dict) or not arguments:
        return ["no args"]

    lines = [
        f"{key}={_argument_preview(arguments.get(key))}"
        for key in sorted(arguments, key=lambda item: str(item))[
            :_BATCH_PREVIEW_ARGUMENTS
        ]
    ]

    if len(arguments) > _BATCH_PREVIEW_ARGUMENTS:
        lines.append(
            f"… +{len(arguments) - _BATCH_PREVIEW_ARGUMENTS} args"
        )

    return lines


def _argument_preview(value: typing.Any) -> str:
    """把参数值转换为单行预览文本。"""
    if isinstance(value, str):
        return repr(_short_text(value))
    if value is None:
        return "None"
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, dict):
        return f"<dict:{len(value)}>"
    if isinstance(value, (list, tuple, set)):
        return f"<{type(value).__name__}:{len(value)}>"

    return _short_text(value)


def _short_text(value: typing.Any, limit: int = 120) -> str:
    """压缩单行文本。"""
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return f"{text[:max(0, limit - 3)]}..."


def _trim_outer_blank_lines(value: typing.Any) -> list[str]:
    """移除预览边界的空白行，同时保留正文内部空行。"""
    lines = str(value or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def _display_line(
    value: typing.Any,
    *,
    prefix: str,
    terminal_width: int | None,
    measure_width: typing.Callable[[str], int] | None
) -> str:
    """按树形前缀后的可用宽度生成单行展示文本。"""
    width_of = measure_width or text_display_width
    text = sanitize_terminal_line(value, measure_width=width_of)
    if not isinstance(terminal_width, int) or terminal_width <= 0:
        return text

    clip = clip_display_text if prefix else clip_trace_title
    return clip(
        text,
        width=max(0, terminal_width - width_of(prefix)),
        measure_width=width_of,
    )


if __name__ == '__main__':
    pass
