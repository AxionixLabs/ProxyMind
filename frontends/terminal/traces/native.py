# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import shlex
import textwrap
import typing

from agent.application.views.commands import (
    command_preview,
    command_text,
)
from agent.application.views.tool_display import (
    NATIVE_TOOL_NAMES,
    ToolDisplayKind,
    tool_display_spec,
)
from frontends.terminal.text import (
    sanitize_terminal_line,
    sanitize_terminal_text,
)
from frontends.terminal.text_layout import (
    clip_display_text,
    text_display_width,
)
from protocol.schema.json_value import JsonValue
from .common import (
    MAX_PREVIEW_WIDTH,
    _adaptive_result_preview,
    SCREEN_PREVIEW_LINES,
    _plain_trace_preview_from_lines,
    _result_payload,
    _short_text,
    _shell_trace_preview_from_lines,
    _summary_lines,
    _terminal_input_preview_from_lines,
    _trace_code_preview_from_lines,
    _trace_preview_from_lines
)
from .models import (
    TraceEntry,
    TracePreview,
)
from .shell_errors import (
    normalize_shell_output_text,
    shell_error_diagnostic_lines,
    shell_output_lines
)

NATIVE_CODING_TRACE_TOOLS = NATIVE_TOOL_NAMES
SHELL_TRACE_TITLE_PREFIX = "• Running "


def coding_trace_tool(name: str) -> bool:
    """判断工具是否使用原生轨迹样式。"""
    return str(name or "").strip() in NATIVE_CODING_TRACE_TOOLS


def _javascript_title(
    title: JsonValue,
    fallback: str,
    status: str,
    *,
    terminal_width: int | None,
    measure_width: typing.Callable[[str], int] | None,
) -> str:
    """将调用标题收为安全的单行，窄屏优先保留执行状态。"""
    width_of = measure_width or text_display_width
    line = sanitize_terminal_line(title, measure_width=width_of) if isinstance(title, str) else ""
    label = " ".join("".join(char for char in line if char.isprintable()).split()) or fallback
    suffix = f" · {status}"
    if terminal_width is not None and terminal_width > 0:
        available = terminal_width - width_of("• " + suffix)
        if available < 1:
            return clip_display_text(f"• {status}", width=terminal_width, measure_width=width_of)
        label = clip_display_text(label, width=available, measure_width=width_of)
    return f"• {label}{suffix}"


def render_tool_start_trace(
    name: str,
    arguments: dict[str, typing.Any],
    *,
    javascript_status: str = "Running",
    terminal_width: int | None = None,
    measure_width: typing.Callable[[str], int] | None = None
) -> str:
    """生成工具开始执行时的轨迹标题。"""
    spec = tool_display_spec(name)
    if spec.kind is ToolDisplayKind.JAVASCRIPT:
        return _javascript_title(
            arguments.get("title"), spec.display_name or name, javascript_status,
            terminal_width=terminal_width, measure_width=measure_width,
        )
    if spec.display_name:
        return f"• {spec.display_name}"
    kind = spec.kind
    if kind is ToolDisplayKind.SHELL:
        command_value = arguments.get("command")
        command = _shell_command_title(
            command_value,
            title_prefix=SHELL_TRACE_TITLE_PREFIX,
            terminal_width=terminal_width,
            measure_width=measure_width,
        )
        return f"• Running {command}".rstrip()
    if kind is ToolDisplayKind.STDIN:
        return ""
    return f"• Calling {str(name or 'tool').strip() or 'tool'}"


def render_tool_start_preview(
    arguments: dict[str, typing.Any],
    *,
    name: str = ""
) -> TracePreview:
    """生成工具开始执行时的参数预览。"""
    if not isinstance(arguments, dict) or not arguments:
        return _trace_preview_from_lines(["no args"])

    spec = tool_display_spec(name)

    if spec.kind is ToolDisplayKind.JAVASCRIPT:

        code = str(arguments.get(spec.source_field or "") or "")
        lines = _javascript_preview_lines(code)

        if not any(line.strip() for line in lines):
            lines = ["(empty cell)"]

        return _trace_code_preview_from_lines(lines)

    if coding_trace_tool(name):
        return TracePreview()

    lines: list[str] = []
    for key in sorted(arguments, key=lambda item: str(item))[:6]:
        value = arguments.get(key)
        lines.append(f"{key}={_argument_preview(value)}")
    if len(arguments) > 6:
        lines.append(f"… +{len(arguments) - 6} args")

    return _trace_preview_from_lines(lines)


def _javascript_preview_lines(code: str) -> list[str]:
    """清理源码边界空行并移除外层文本带入的公共缩进。"""
    normalized = str(code or "").replace("\r\n", "\n").replace("\r", "\n")
    trimmed = normalized.strip("\n")

    lines = trimmed.split("\n") if trimmed else []
    if len(lines) < 2 or lines[0] != lines[0].lstrip():
        return lines

    tail = lines[1:]
    last = next((line.lstrip() for line in reversed(tail) if line.strip()), "")

    if not last.startswith((")", "]", "}")):
        return lines

    normalized_tail = textwrap.dedent("\n".join(tail)).split("\n")
    return [lines[0], *normalized_tail]


def render_tool_result_preview(
    name: str,
    data: typing.Any = None,
    *,
    arguments: dict[str, typing.Any] | None = None,
    ok: bool | None = None
) -> TracePreview:
    """根据工具结果和参数生成结果预览。"""
    data = _result_payload(data)
    if not data:
        return TracePreview()

    is_error = (not ok) if isinstance(ok, bool) else data.get("ok") is False

    kind = tool_display_spec(name).kind

    if kind in {ToolDisplayKind.SHELL, ToolDisplayKind.STDIN}:
        if kind is ToolDisplayKind.STDIN:
            stdin = str((arguments or {}).get("stdin") or "")
            lines = shell_output_lines(stdin)
            if not lines:
                return TracePreview()

            return _terminal_input_preview_from_lines(lines)

        if is_error:
            lines = _shell_command_ordered_output_lines(data)
            if not lines:
                lines = _shell_command_error_context_lines(data)

        else:
            lines = _shell_command_ordered_output_lines(data)
            if not lines:
                stdout_source = data.get("output") or data.get("stdout")
                lines = shell_output_lines(stdout_source)
                err_lines = shell_output_lines(data.get("stderr"))

                if lines and err_lines:
                    lines.extend(err_lines)
                elif err_lines:
                    lines = err_lines

        if not lines:
            lines = _shell_command_empty_preview_lines(data, is_error=is_error)

        return _shell_trace_preview_from_lines(
            lines,
            kind="text" if is_error else "plain",
            complete=not any(
                data.get(key) for key in (
                    "truncated", "output_truncated", "stdout_truncated",
                    "stderr_truncated", "output_lines_dropped",
                )
            ),
        )

    if kind is ToolDisplayKind.JAVASCRIPT:
        source = data.get("error") if is_error else data.get("output")
        return javascript_result_preview(source if isinstance(source, str) else "", ok=not is_error)

    if kind is ToolDisplayKind.JAVASCRIPT_RESET:
        source = data.get("error") if is_error else None

        lines = shell_output_lines(source)
        if not lines:
            lines = ["JavaScript kernel reset failed." if is_error else "JavaScript kernel reset."]
        return _trace_preview_from_lines(lines) if is_error else _plain_trace_preview_from_lines(lines)

    return TracePreview()


def javascript_result_preview(output: str, *, ok: bool) -> TracePreview:
    """仅为实际存在的脚本输出或公开错误创建预览。"""
    lines = shell_output_lines(output)
    if not lines:
        return TracePreview()
    return _adaptive_result_preview(lines, ok=ok, plain_fallback=ok)


def render_tool_result_entries(
    name: str,
    arguments: dict[str, typing.Any],
    *,
    ok: bool,
    data: typing.Any = None,
    cost_ms: int | None = None
) -> list[TraceEntry]:
    """生成工具结果可独立展示的轨迹列表。"""
    args = arguments if isinstance(arguments, dict) else {}

    return [TraceEntry(
        title=render_tool_trace(
            name,
            args,
            ok=ok,
            data=data,
            cost_ms=cost_ms
        ),
        preview=render_tool_result_preview(name, data, arguments=args, ok=ok),
        ok=ok
    )]


def _script_status(ok: bool, error: JsonValue, permission: JsonValue) -> str:
    """只解释运行时的完整错误回执，脚本输出和普通异常不改变授权状态。"""
    if ok:
        return "Completed"
    if isinstance(permission, str):
        return "Permission required"
    if not isinstance(error, str):
        return "Failed"
    device, separator, detail = error.partition(" action ")
    suffix = ". Do not replay. Variables cleared."
    if separator and device in {"Browser", "Desktop"} and detail.endswith(suffix):
        reason = detail.removesuffix(suffix)
        return {
            "cancelled": "Cancelled",
            "declined": "Denied",
            "approval timed out": "Approval timed out",
            "approval unavailable": "Approval unavailable",
            "stale target": "Target changed",
            "permission denied": "Permission denied",
            "input busy": "Input busy",
            "desktop busy": "Desktop busy",
            "delivery uncertain": "Delivery unconfirmed",
            "driver failed": "Driver error",
            "requires a desktop driver update": "Driver update required",
            "application match is ambiguous": "Multiple matches",
            "application failed to open": "Launch failed",
        }.get(reason, "Failed")
    return {
        "Execution cancelled": "Cancelled",
        "Execution declined": "Denied",
        "Script approval timed out. No script was run.": "Approval timed out",
    }.get(error, "Failed")


def render_tool_trace(
    name: str,
    arguments: dict[str, typing.Any],
    *,
    ok: bool,
    data: typing.Any = None,
    cost_ms: int | None = None,
    terminal_width: int | None = None,
    measure_width: typing.Callable[[str], int] | None = None
) -> str:
    """生成工具执行完成后的轨迹标题。"""
    _ = cost_ms

    args = arguments if isinstance(arguments, dict) else {}
    payload = _result_payload(data)
    spec = tool_display_spec(name)
    if spec.kind is ToolDisplayKind.JAVASCRIPT:
        return _javascript_title(
            args.get("title"), spec.display_name or name,
            _script_status(ok, payload.get("error"), payload.get("permission_required")),
            terminal_width=terminal_width, measure_width=measure_width,
        )
    if spec.display_name:
        return f"• {spec.display_name}"
    kind = spec.kind

    if kind in {ToolDisplayKind.SHELL, ToolDisplayKind.STDIN}:
        if kind is ToolDisplayKind.STDIN:
            stdin = str(args.get("stdin") or "")
            control = str(
                args.get("control")
                or payload.get("control")
                or "none"
            ).strip().lower()

            title_prefix = (
                "↳ Interacted with background terminal · "
                if stdin or control != "none"
                else "• Waited for background terminal · "
            )
            command = _shell_command_title(
                payload.get("command") or args.get("command"),
                title_prefix=title_prefix,
                terminal_width=terminal_width,
                measure_width=measure_width,
            )
            return f"{title_prefix}{command}".rstrip()

        display_prefix = "• Ran "
        if name == "exec_command":
            if payload.get("status") == "running":
                display_prefix = "• Running "
            elif payload.get("source") == "userShell":
                display_prefix = "• You ran "
        command = _shell_command_title(
            payload.get("command") or args.get("command"),
            title_prefix=SHELL_TRACE_TITLE_PREFIX,
            terminal_width=terminal_width,
            measure_width=measure_width,
        )
        return f"{display_prefix}{command}".rstrip()

    summary = _short_text(args, 100)
    detail = f" {summary}" if summary else ""

    return f"• Ran {name}{detail}"


def _shell_command_error_context_lines(
    data: dict[str, typing.Any],
    *,
    max_context_lines: int = SCREEN_PREVIEW_LINES
) -> list[str]:
    """生成 shell_command 失败输出的上下文行。"""
    stderr_lines = shell_output_lines(data.get("stderr"))
    stdout_lines = shell_output_lines(data.get("stdout"))
    stream_lines = stderr_lines or stdout_lines or shell_output_lines(data.get("output"))

    if not stream_lines:
        return _summary_lines(
            ("error", data.get("error")),
        )

    diagnostic = shell_error_diagnostic_lines(
        stream_lines, max_context_lines=max_context_lines
    )
    if diagnostic:
        return diagnostic

    if len(stream_lines) > max_context_lines:
        tail_limit = max(1, int(max_context_lines or 1) - 1)
        tail_lines = _shell_tail_preview_lines(stream_lines, tail_limit)

        omitted = max(0, len(stream_lines) - len(tail_lines))

        return [
            f"… +{omitted} lines",
            *tail_lines
        ]

    return stream_lines


def _shell_command_ordered_output_lines(
    data: dict[str, typing.Any]
) -> list[str]:
    """读取按接收顺序保存的 shell 输出行。"""
    values = data.get("output_lines")
    if not isinstance(values, (list, tuple)):
        return []

    lines: list[str] = []
    for item in values:
        text = normalize_shell_output_text(item).rstrip()
        if text.strip():
            lines.append(text)
    return lines


def _shell_tail_preview_lines(lines: list[str], limit: int) -> list[str]:
    """返回尾部有信息量的行，避免空行占满失败预览。"""
    wanted = max(1, int(limit or 1))

    picked: list[str] = []

    for line in reversed(lines):
        if str(line or "").strip():
            picked.append(line)
        if len(picked) >= wanted:
            break

    if picked:
        return list(reversed(picked))

    return lines[-wanted:]


def _shell_command_empty_preview_lines(
    data: dict[str, typing.Any],
    *,
    is_error: bool
) -> list[str]:
    """生成 shell_command 无输出时的预览；失败时避免伪造 Line 块。"""
    if not is_error:
        return ["(no output)"]

    exit_code = data.get("exit_code")
    if isinstance(exit_code, int):
        summary = f"Command failed with exit code {exit_code}"
    else:
        summary = "Command failed"

    details = []

    runtime = data.get("runtime")
    if isinstance(runtime, dict):
        name = str(runtime.get("name") or "").strip()
        prefix = runtime.get("prefix")

        if isinstance(prefix, list):
            shell = " ".join(str(item) for item in prefix if str(item or "").strip())
        else:
            shell = str(runtime.get("executable") or "").strip()

        if name or shell:
            details.append(f"runtime: {name or shell}")

    details.append("stderr empty")
    if details:
        summary = f"{summary} ({', '.join(details)})"

    return [summary]


def _shell_command_title(
    command: typing.Any,
    *,
    title_prefix: str = SHELL_TRACE_TITLE_PREFIX,
    terminal_width: int | None = None,
    measure_width: typing.Callable[[str], int] | None = None
) -> str:
    """生成 shell_command 标题中的命令摘要。"""
    lines = _shell_command_raw_lines(command)
    source = lines[0] if lines else "shell command"

    width_of = measure_width or text_display_width
    text = sanitize_terminal_text(source, measure_width=width_of).strip() or "shell command"
    if not isinstance(terminal_width, int) or terminal_width <= 0:
        if len(text) <= MAX_PREVIEW_WIDTH:
            return text
        return f"{text[:MAX_PREVIEW_WIDTH - 3]}..."

    available = max(
        0,
        terminal_width - max(0, width_of(title_prefix)),
    )

    return clip_display_text(
        text,
        width=available,
        measure_width=width_of,
    )


def _shell_title_text(text: str) -> str:
    """按内核的 shlex 序列化还原单层 Shell 包装，参数无法明确识别时保留原文。"""
    lower = text.casefold()
    if not any(marker in lower for marker in (" -lc ", " -c ", " -command ")):
        return text
    try:
        parts = shlex.split(text)
    except ValueError:
        return text
    if len(parts) not in {3, 4}:
        return text
    shell = parts[0].replace("\\", "/").rsplit("/", 1)[-1]
    if shell in {"bash", "sh", "zsh"} and len(parts) == 3 and parts[1] in {"-c", "-lc"}:
        return parts[2]
    if shell.casefold().removesuffix(".exe") in {"pwsh", "powershell"}:
        if len(parts) == 4 and parts[1].casefold() != "-noprofile":
            return text
        if parts[-2].casefold() in {"-c", "-command"}:
            return parts[-1]
    return text


def _shell_command_raw_lines(command: typing.Any) -> list[str]:
    """标题只剥离能明确识别的单层 Shell 包装，原始命令仍保留在完整记录中。"""
    text = command_preview(command).title if isinstance(command, list) else _shell_title_text(command_text(command))
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    while lines and not lines[-1]:
        lines.pop()

    return lines


def _argument_preview(value: typing.Any) -> str:
    """把参数值转换为单行预览文本。"""
    if isinstance(value, str):
        text = _short_text(value, MAX_PREVIEW_WIDTH)
        return repr(text)
    if isinstance(value, (int, float, bool)) or value is None:
        return str(value)
    if isinstance(value, dict):
        return f"<dict:{len(value)}>"
    if isinstance(value, (list, tuple, set)):
        return f"<{type(value).__name__}:{len(value)}>"

    return _short_text(value, MAX_PREVIEW_WIDTH)


if __name__ == '__main__':
    pass
