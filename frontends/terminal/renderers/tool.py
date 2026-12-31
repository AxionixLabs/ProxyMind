# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import json
import typing
from dataclasses import replace

from agent.application.views import (
    GenericToolResultView,
    NativeToolResultView,
    ToolStartView,
)
from agent.application.views.commands import command_text
from agent.application.views.tool_display import (
    ToolDisplayKind,
    tool_display_spec,
)
from agent.ports.presentation import (
    StyledBlock,
    TextSpan,
    TextStyle,
)
from frontends.terminal.highlighting import SyntaxTheme
from frontends.terminal.text import (
    sanitize_terminal_line,
    sanitize_terminal_text,
)
from frontends.terminal.semantic_styles import (
    TerminalSemanticRole,
    semantic_text_style,
)
from frontends.terminal.text_layout import (
    clip_display_text,
    text_display_width,
)
from frontends.terminal.shell_cell import (
    ShellCellState,
    project_shell_receipt,
    shell_receipt_spans,
    shell_result_marker_style,
    shell_result_glyph,
)
from frontends.terminal.styles import (
    TraceGlyph,
    trace_glyph,
    clip_trace_title,
)
from frontends.terminal.traces.command_parts import shell_dialect_from_snapshot
from frontends.terminal.traces.generic import render_generic_tool_result_preview
from frontends.terminal.traces.models import (
    TraceEntry,
    TracePreview,
)
from frontends.terminal.traces.native import (
    javascript_result_preview,
    render_tool_result_entries,
    render_tool_start_preview,
    render_tool_start_trace,
    render_tool_trace,
)
from frontends.terminal.traces.render import render_tool_trace_parts
from ..formatting import format_duration_ms
from .computer import (
    computer_action,
    render_computer_activity,
)

TRANSCRIPT_SUCCESS_STYLE = semantic_text_style(
    TerminalSemanticRole.SUCCESS,
    bold=True,
)
TRANSCRIPT_FAILURE_STYLE = semantic_text_style(
    TerminalSemanticRole.FAILURE,
    bold=True,
)
TRANSCRIPT_DURATION_STYLE = TextStyle(dim=True)


def _browsing_summary(
    view: ToolStartView | GenericToolResultView,
    *,
    terminal_width: int | None = None,
    measure_width: typing.Callable[[str], int] | None = None,
    transcript: bool = False,
) -> StyledBlock | None:
    """将网页动作和已查看的图片压缩为一行，完整记录保留原始目标。"""
    completed = isinstance(view, GenericToolResultView)
    if isinstance(view, GenericToolResultView) and not view.ok:
        return None
    if view.name == "web_search":
        action = view.arguments.get("action")
        detail = view.text if isinstance(view, GenericToolResultView) else ""
        if action == "openPage":
            label = "Opened" if completed else "Opening"
            if not detail:
                label += " page"
        elif action == "findInPage":
            label = "Searched" if completed else "Searching"
            label += " for" if view.arguments.get("pattern") else " page"
        elif completed:
            label = "Searched the web"
            if detail:
                detail = "for " + detail
        else:
            label = "Browsing the web"
    elif view.name == "image_generation":
        label = "Generated image" if completed else "Generating image"
        target = view.arguments.get("path") or view.arguments.get("file_id")
        detail = target if isinstance(target, str) else ""
        if not transcript:
            detail = detail.replace("\\", "/").rsplit("/", 1)[-1]
    elif view.name == "view_image" and isinstance(view, GenericToolResultView):
        path = view.arguments.get("path")
        if not isinstance(path, str) or not path:
            return None
        label = "Viewed image"
        detail = path if transcript else path.replace("\\", "/").rsplit("/", 1)[-1]
    else:
        return None
    line = _display_title(
        f"• {label} {detail}", terminal_width=terminal_width, measure_width=measure_width,
    )
    end = 2 + len(label)
    return StyledBlock(
        plain_text=line,
        spans=(
            TextSpan(line[:2], TextStyle(dim=True)),
            TextSpan(line[2:end], TextStyle(bold=True)),
            TextSpan(line[end:], TextStyle(dim=view.name in {"view_image", "image_generation"})),
        ),
        preserve_spans=True,
    )


def render_tool_start_view(
    view: ToolStartView,
    *,
    javascript_status: str = "Running",
    terminal_width: int | None = None,
    measure_width: typing.Callable[[str], int] | None = None,
    syntax_theme: SyntaxTheme = SyntaxTheme.ANSI,
) -> StyledBlock:
    """把普通工具开始视图转换为中立展示块。"""
    summary = _browsing_summary(view, terminal_width=terminal_width, measure_width=measure_width)
    if summary is not None:
        return summary
    spec = tool_display_spec(view.name)

    if spec.kind is ToolDisplayKind.COMPUTER:
        return render_computer_activity((computer_action(view),), finished=False,
                                       terminal_width=terminal_width, measure_width=measure_width)

    title = _display_title(
        render_tool_start_trace(
            view.name,
            view.arguments,
            javascript_status=javascript_status,
            terminal_width=terminal_width,
            measure_width=measure_width,
        ),
        terminal_width=terminal_width,
        measure_width=measure_width,
        preserve_spacing=spec.kind is ToolDisplayKind.SHELL,
    )
    preview = render_tool_start_preview(view.arguments, name=view.name)

    spans = tuple(render_tool_trace_parts(
        title,
        preview=preview,
        ok=None,
        literal_title=spec.kind is ToolDisplayKind.JAVASCRIPT,
        terminal_width=terminal_width,
        measure_width=measure_width,
        syntax_theme=syntax_theme,
    ))

    return StyledBlock(
        plain_text=(
            "".join(span.text for span in spans)
            if isinstance(terminal_width, int) and terminal_width > 0
            else title
        ),
        spans=spans,
    )


def render_generic_tool_result_view(
    view: GenericToolResultView,
    *,
    terminal_width: int | None = None,
    measure_width: typing.Callable[[str], int] | None = None,
    syntax_theme: SyntaxTheme = SyntaxTheme.ANSI,
) -> StyledBlock:
    """把普通工具结果视图转换为中立展示块。"""
    summary = _browsing_summary(view, terminal_width=terminal_width, measure_width=measure_width)
    if summary is not None:
        return summary
    preview = render_generic_tool_result_preview(
        view.text or ("Completed (no text output)" if view.ok else view.status.capitalize()),
        ok=view.ok,
        adaptive=view.name != "view_image",
    )
    title = _display_title(
        _generic_result_title(view),
        terminal_width=terminal_width,
        measure_width=measure_width,
    )
    if view.name == "view_image":
        marker = trace_glyph(
            TraceGlyph.SUCCESS if view.ok else (
                TraceGlyph.UNCONFIRMED if view.status in {"declined", "cancelled"} else TraceGlyph.FAILURE
            ),
            monochrome=syntax_theme is SyntaxTheme.NONE,
        )
        detail_spans = render_tool_trace_parts(
            "",
            preview=replace(preview, kind="plain"),
            terminal_width=terminal_width,
            measure_width=measure_width,
        )
        spans = (
            TextSpan(marker + title[1:2], TextStyle(dim=True)) if title.startswith("•")
            else TextSpan(title[:2], TextStyle(dim=True)),
            TextSpan(title[2:], TextStyle(bold=True)),
            *((TextSpan("\n"), *detail_spans) if detail_spans else ()),
        )
    else:
        spans = tuple(render_tool_trace_parts(
            title,
            preview=preview,
            ok=view.ok,
            terminal_width=terminal_width,
            measure_width=measure_width,
            syntax_theme=syntax_theme,
        ))
    if (
        syntax_theme is SyntaxTheme.NONE and not view.ok
        and view.status in {"cancelled", "declined"}
        and spans and spans[0].text == TraceGlyph.FAILURE.value
    ):
        spans = (replace(spans[0], text=TraceGlyph.UNCONFIRMED.value), *spans[1:])
    return StyledBlock(
        plain_text=(
            "".join(span.text for span in spans)
            if syntax_theme is SyntaxTheme.NONE or (isinstance(terminal_width, int) and terminal_width > 0)
            else _generic_trace_text(title, preview)
        ),
        spans=spans,
        preserve_spans=True,
    )


def render_native_tool_result_view(
    view: NativeToolResultView,
    *,
    terminal_width: int | None = None,
    measure_width: typing.Callable[[str], int] | None = None,
    syntax_theme: SyntaxTheme = SyntaxTheme.ANSI,
) -> tuple[StyledBlock, ...]:
    """把原生编码工具结果视图转换为中立展示块。"""
    if view.status == "declined":
        title = _display_title(
            _declined_command(view), terminal_width=terminal_width, measure_width=measure_width,
        )
        return (StyledBlock(plain_text=title, spans=(
            TextSpan(title, semantic_text_style(TerminalSemanticRole.ATTENTION)),
        )),)
    spec = tool_display_spec(view.name)
    if spec.kind is ToolDisplayKind.COMPUTER:
        return (render_computer_activity((computer_action(view),), finished=True,
                                        terminal_width=terminal_width, measure_width=measure_width,
                                        monochrome=syntax_theme is SyntaxTheme.NONE),)
    if spec.kind is ToolDisplayKind.JAVASCRIPT:
        return (render_javascript_result_view(
            view,
            terminal_width=terminal_width,
            measure_width=measure_width,
            syntax_theme=syntax_theme,
        ),)

    blocks: list[StyledBlock] = []

    for entry in _native_entries(view):
        title = _native_result_title(
            view,
            entry.title,
            terminal_width=terminal_width,
            measure_width=measure_width,
        )
        payload = _native_payload(view.data)
        spans = tuple(render_tool_trace_parts(
            title,
            preview=entry.preview,
            ok=None if (
                spec.kind is ToolDisplayKind.SHELL
                and payload.get("status") == "running" and entry.ok
            ) else entry.ok,
            syntax_theme=syntax_theme,
            shell_dialect=shell_dialect_from_snapshot(payload),
            terminal_width=(terminal_width if spec.kind in {
                ToolDisplayKind.SHELL,
                ToolDisplayKind.STDIN,
            } else None),
            measure_width=measure_width,
        ))
        receipt_spans: tuple[TextSpan, ...] = ()
        if spec.kind is ToolDisplayKind.SHELL and (
            payload.get("status") in ("exited", "running")
            or type(payload.get("exit_code")) is int
            or type(payload.get("elapsed_ms")) is int
            or view.cost_ms is not None
            or not view.ok
        ):
            receipt = project_shell_receipt(
                payload,
                running=payload.get("status") == "running",
                tool_ok=view.ok,
                tool_cost_ms=view.cost_ms,
            )
            if spans and title.startswith("•"):
                spans = (TextSpan(
                    shell_result_glyph(receipt.state, monochrome=syntax_theme is SyntaxTheme.NONE),
                    shell_result_marker_style(receipt.state),
                ), *spans[1:])
            receipt_spans = shell_receipt_spans(
                receipt, terminal_width=terminal_width or 120,
                measure_width=measure_width or text_display_width,
            )
        elif spec.kind is ToolDisplayKind.SHELL and syntax_theme is SyntaxTheme.NONE and spans and title.startswith("•"):
            # 缺少进程回执时不把工具返回成功解释为进程完成。
            spans = (TextSpan(
                TraceGlyph.UNKNOWN.value, shell_result_marker_style(ShellCellState.UNKNOWN),
            ), *spans[1:])
        blocks.append(StyledBlock(
            plain_text=(
                "".join(span.text for span in (*spans, *receipt_spans))
                if syntax_theme is SyntaxTheme.NONE
                else _coding_trace_text(title, entry.preview) + "".join(
                    span.text for span in receipt_spans
                )
            ),
            spans=(*spans, *receipt_spans),
            preserve_spans=True,
        ))
    return tuple(blocks)


def render_javascript_result_view(
    view: NativeToolResultView,
    *,
    terminal_width: int | None = None,
    measure_width: typing.Callable[[str], int] | None = None,
    syntax_theme: SyntaxTheme = SyntaxTheme.ANSI,
) -> StyledBlock:
    """把 JavaScript 执行结果转换为完成态展示块。"""
    title = render_tool_trace(
        view.name, view.arguments, ok=view.ok, data=view.data,
        terminal_width=terminal_width, measure_width=measure_width,
    )
    result_preview = javascript_result_preview(_javascript_result_text(view), ok=view.ok)

    spans = tuple(render_tool_trace_parts(
        _display_title(title, terminal_width=terminal_width, measure_width=measure_width),
        preview=result_preview,
        ok=view.ok,
        literal_title=True,
        syntax_theme=syntax_theme,
        terminal_width=terminal_width,
        measure_width=measure_width,
    ))
    return StyledBlock(
        plain_text=(
            "".join(span.text for span in spans)
            if syntax_theme is SyntaxTheme.NONE or (isinstance(terminal_width, int) and terminal_width > 0)
            else _coding_trace_text(title, result_preview)
        ),
        spans=spans,
        preserve_spans=True,
    )


def render_javascript_result_transcript_view(view: NativeToolResultView) -> StyledBlock:
    """将同一调用的完整源码和输出保留在一个记录块中。"""
    title = render_tool_trace(view.name, view.arguments, ok=view.ok, data=view.data)
    source = _javascript_source(view)
    output = _javascript_result_text(view)
    body = "\n\n".join(part for part in (source, output) if part)
    return _transcript_block(title, body)


def render_javascript_result_raw_text(view: NativeToolResultView) -> str:
    """返回 JavaScript 执行结果的不含视觉装饰文本。"""
    return _javascript_result_text(view)


def render_tool_start_transcript_view(
    view: ToolStartView, *, javascript_status: str = "Running",
) -> StyledBlock:
    """把工具启动信息转换为完整记录块。"""
    summary = _browsing_summary(view, transcript=True)
    if summary is not None:
        return summary
    spec = tool_display_spec(view.name)

    if spec.kind is ToolDisplayKind.SHELL:
        command = _command_text(view.arguments.get("command"))
        return _transcript_block(
            render_tool_start_trace(view.name, view.arguments),
            f"$ {command}" if command else "",
        )
    if spec.kind is ToolDisplayKind.STDIN:
        return _transcript_block("", "")
    if spec.kind is ToolDisplayKind.JAVASCRIPT:
        return _transcript_block(
            render_tool_start_trace(view.name, view.arguments, javascript_status=javascript_status),
            _javascript_source(view),
        )

    return _transcript_block(
        render_tool_start_trace(view.name, view.arguments),
        _json_text(view.arguments),
    )


def render_generic_tool_result_transcript_view(view: GenericToolResultView) -> StyledBlock:
    """把普通工具结果转换为完整记录块。"""
    summary = _browsing_summary(view, transcript=True)
    if summary is not None:
        return summary
    body = render_generic_tool_result_raw_text(view)
    return _transcript_block(_generic_result_title(view), body)


def render_native_tool_result_transcript_view(view: NativeToolResultView) -> tuple[StyledBlock, ...]:
    """把原生编码工具结果转换为完整记录块。"""
    if view.status == "declined":
        return (StyledBlock(plain_text=_declined_command(view)),)
    spec = tool_display_spec(view.name)
    if spec.kind is ToolDisplayKind.COMPUTER:
        return (_transcript_block("Used computer" if view.ok else "Computer action failed",
                                  "\n".join(part for part in (_json_text(view.arguments), view.text, _json_text(view.data)) if part)),)
    if spec.kind is ToolDisplayKind.JAVASCRIPT:
        return (render_javascript_result_transcript_view(view),)

    payload = _native_payload(view.data)
    entries = _native_entries(view)

    title = entries[0].title if entries else f"• Ran {view.name}"

    if spec.kind is ToolDisplayKind.SHELL:
        command = _command_text(
            payload.get("command") or view.arguments.get("command")
        )
        output = _native_output_text(payload)

        body = "\n".join(
            item for item in (f"$ {command}" if command else "", output) if item
        )

        if payload.get("status") == "running" and view.ok:
            return (_transcript_block(title, body),)

        return (_command_result_transcript_block(
            title,
            body,
            ok=view.ok,
            cost_ms=view.cost_ms,
            exit_code=payload.get("exit_code"),
        ),)

    if spec.kind is ToolDisplayKind.STDIN:
        stdin = str(view.arguments.get("stdin") or "")
        return (_transcript_block(title, _interaction_input_body(stdin)),)

    return (_transcript_block(title, _json_text(payload or view.data)),)


def render_tool_start_raw_text(view: ToolStartView) -> str:
    """把工具启动信息转换为无装饰文本。"""
    spec = tool_display_spec(view.name)

    if spec.kind is ToolDisplayKind.SHELL:
        return _command_text(view.arguments.get("command"))
    if spec.kind is ToolDisplayKind.JAVASCRIPT:
        return _javascript_source(view)
    if spec.kind is ToolDisplayKind.STDIN:
        return ""

    return _json_text(view.arguments)


def render_generic_tool_result_raw_text(view: GenericToolResultView) -> str:
    """把普通工具结果转换为无装饰文本。"""
    if view.arguments:
        return f"Arguments:\n{_json_text(view.arguments)}\n\nResult:\n{view.text}"
    return view.text


def render_native_tool_result_raw_text(view: NativeToolResultView) -> tuple[str, ...]:
    """把原生工具结果转换为无装饰文本块。"""
    if view.status == "declined":
        return (_declined_command(view),)
    spec = tool_display_spec(view.name)
    if spec.kind is ToolDisplayKind.COMPUTER:
        return ("\n".join(part for part in (_json_text(view.arguments), view.text, _json_text(view.data)) if part),)

    if spec.kind is ToolDisplayKind.JAVASCRIPT:
        return (render_javascript_result_raw_text(view),)

    payload = _native_payload(view.data)

    if spec.kind is ToolDisplayKind.SHELL:
        command = _command_text(
            payload.get("command") or view.arguments.get("command")
        )
        output = _native_output_text(payload)
        return ("\n".join(item for item in (command, output) if item),)

    if spec.kind is ToolDisplayKind.STDIN:
        stdin = str(view.arguments.get("stdin") or "")
        command = _command_text(
            payload.get("command") or view.arguments.get("command")
        )
        action = (
            "Interacted with background terminal"
            if stdin or _terminal_control(view, payload) != "none"
            else "Waited for background terminal"
        )
        heading = f"{action}: {command}" if command else action
        input_text = _interaction_input_text(stdin)
        return ("\n".join(item for item in (heading, input_text) if item),)

    return (_json_text(payload or view.data),)


def _generic_result_title(view: GenericToolResultView) -> str:
    """返回普通工具结果的终端标题。"""
    if view.name == "view_image":
        return "• Viewed Image"
    status = "" if view.ok else f" · {view.status}"
    return f"• Called {view.name}{status}"


def _native_entries(view: NativeToolResultView) -> tuple[TraceEntry, ...]:
    """在终端边界从语义视图生成工具轨迹。"""
    return tuple(render_tool_result_entries(
        view.name,
        view.arguments,
        ok=view.ok,
        data=view.data,
        cost_ms=view.cost_ms,
    ))


def _transcript_block(title: str, body: str) -> StyledBlock:
    """生成不截断正文内容的记录块。"""
    heading = str(title or "").rstrip()
    content = str(body or "").strip("\n")
    text = f"{heading}\n{content}" if heading and content else heading or content
    return StyledBlock(plain_text=text)


def _interaction_input_body(stdin: str) -> str:
    """生成后台终端交互记录中的输入正文。"""
    lines = _interaction_input_text(stdin).split("\n")
    if not any(line for line in lines):
        return ""
    return "\n".join(
        f"  └ {line}" if index == 0 else f"    {line}"
        for index, line in enumerate(lines)
    ).rstrip()


def _interaction_input_text(stdin: str) -> str:
    """规范化终端输入并移除仅由发送换行产生的尾部空行。"""
    lines = str(stdin or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _terminal_control(
    view: NativeToolResultView,
    payload: dict[str, typing.Any],
) -> str:
    """返回后台终端交互使用的控制动作。"""
    return str(
        view.arguments.get("control")
        or payload.get("control")
        or "none"
    ).strip().lower()


def _command_result_transcript_block(
    title: str,
    body: str,
    *,
    ok: bool,
    cost_ms: int | None,
    exit_code: typing.Any
) -> StyledBlock:
    """在完整命令输出底部追加静态执行结果。"""
    block = _transcript_block(title, body)
    if cost_ms is None:
        return block

    icon = "✓" if ok else "✗"

    icon_style = (
        TRANSCRIPT_SUCCESS_STYLE if ok else TRANSCRIPT_FAILURE_STYLE
    )

    code = (
        exit_code
        if not ok and isinstance(exit_code, int) and not isinstance(exit_code, bool)
        else None
    )

    status_spans = [TextSpan(icon, icon_style)]

    if code is not None:
        status_spans.append(TextSpan(f" ({code})"))
    status_spans.append(TextSpan(
        f" • {format_duration_ms(cost_ms)}",
        TRANSCRIPT_DURATION_STYLE,
    ))

    separator = "\n" if block.plain_text else ""
    status_text = "".join(span.text for span in status_spans)

    return StyledBlock(
        plain_text=f"{block.plain_text}{separator}{status_text}",
        spans=(
            *((TextSpan(f"{block.plain_text}{separator}"),) if separator else ()),
            *status_spans,
        ),
    )


def _declined_command(view: NativeToolResultView) -> str:
    """展示审批拒绝，避免为未启动的命令生成进程回执。"""
    command = _command_text(view.arguments.get("command"))
    return f"Command declined · {command}" if command else "Command declined"


def _command_text(value: typing.Any) -> str:
    """返回保留换行的完整命令文本。"""
    if isinstance(value, list):
        return command_text(value)
    return str(value or "").strip()


def _native_payload(value: typing.Any) -> dict[str, typing.Any]:
    """提取原生工具结果中的结构化载荷。"""
    if not isinstance(value, dict):
        return {}

    results = value.get("results")

    if isinstance(results, list):
        for item in results:
            data = item.get("data") if isinstance(item, dict) else None
            if isinstance(data, dict):
                return _string_keyed_payload(data)

    return _string_keyed_payload(value)


def _string_keyed_payload(
    value: typing.Mapping[typing.Any, typing.Any],
) -> dict[str, typing.Any]:
    """复制结构化载荷并校验其字段名为字符串。"""
    normalized: dict[str, typing.Any] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise TypeError("native tool payload fields must use string keys")
        normalized[key] = item
    return normalized


def _native_output_text(payload: dict[str, typing.Any]) -> str:
    """按接收顺序返回原生命令已经保留的完整输出。"""
    output_lines = payload.get("output_lines")
    if isinstance(output_lines, (list, tuple)) and output_lines:
        return "\n".join(str(item or "").rstrip("\n") for item in output_lines)

    output = payload.get("output")
    if isinstance(output, str):
        return output
    if output is not None:
        return _json_text(output)

    stdout = str(payload.get("stdout") or "")
    stderr = str(payload.get("stderr") or "")

    return f"{stdout}{stderr}"


def _native_result_title(
    view: NativeToolResultView,
    fallback: str,
    *,
    terminal_width: int | None,
    measure_width: typing.Callable[[str], int] | None
) -> str:
    """返回按当前终端宽度生成的原生工具结果标题。"""
    if tool_display_spec(view.name).kind not in {
        ToolDisplayKind.SHELL,
        ToolDisplayKind.STDIN,
    }:
        return fallback
    title = render_tool_trace(
        view.name,
        view.arguments,
        ok=view.ok,
        data=view.data,
        cost_ms=view.cost_ms,
        terminal_width=terminal_width,
        measure_width=measure_width,
    )
    return _display_title(
        title,
        terminal_width=terminal_width,
        measure_width=measure_width,
        preserve_spacing=tool_display_spec(view.name).kind is ToolDisplayKind.SHELL,
    )


def _javascript_source(view: ToolStartView | NativeToolResultView) -> str:
    """读取完整脚本并过滤终端控制序列。"""
    field = tool_display_spec(view.name).source_field
    value = view.arguments.get(field) if field else None
    return sanitize_terminal_text(value) if isinstance(value, str) else ""


def _javascript_result_text(view: NativeToolResultView) -> str:
    """空字符串表示无输出，仅在缺少结构化结果时使用动态调用的原文。"""
    payload = _native_payload(view.data)
    value = payload.get("output") if view.ok else payload.get("error")
    if value is None:
        value = view.text
    return sanitize_terminal_text(value if isinstance(value, str) else _json_text(value))


def _json_text(value: typing.Any) -> str:
    """把结构化值转换为稳定的完整文本。"""
    if value in (None, {}, [], ()):
        return ""

    return json.dumps(
        value,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
        default=str,
    )


def _generic_trace_text(title: str, preview: TracePreview) -> str:
    """生成普通工具结果的记录文本。"""
    if not preview.full:
        return title

    indented_preview = preview.full.replace("\n", "\n    ")
    return f"{title}\n  └ {indented_preview}"


def _coding_trace_text(title: str, preview: TracePreview) -> str:
    """生成原生编码工具结果的记录文本。"""
    if not preview.full:
        return title

    indented_preview = preview.full.replace("\n", "\n    ")
    return f"{title}\n  └ {indented_preview}"


def _display_title(
    title: str,
    *,
    terminal_width: int | None,
    measure_width: typing.Callable[[str], int] | None,
    preserve_spacing: bool = False,
) -> str:
    """返回适合当前终端宽度的单行工具标题。"""
    width_of = measure_width or text_display_width
    text = (
        sanitize_terminal_text(title, measure_width=width_of).replace("\n", " ").strip()
        if preserve_spacing
        else sanitize_terminal_line(title, measure_width=width_of)
    )
    if not isinstance(terminal_width, int) or terminal_width <= 0:
        return text
    return clip_trace_title(
        text,
        width=terminal_width,
        measure_width=width_of,
    )


if __name__ == '__main__':
    pass
