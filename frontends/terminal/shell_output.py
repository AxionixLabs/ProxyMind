# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import json
import re
import typing
from collections.abc import Sequence
from dataclasses import replace
from enum import Enum

from agent.ports.presentation import (
    TextSpan,
    TextStyle,
)
from frontends.terminal.highlighting import SyntaxTheme
from frontends.terminal.semantic_styles import (
    ShellTokenRole,
    TerminalSemanticRole,
    TerminalThemeTone,
    semantic_text_style,
    shell_syntax_style,
)

from frontends.terminal.text_layout import (
    clip_display_text,
    text_display_width,
)

MAX_FORMAT_LINES = 2000
MAX_FORMAT_CHARS = 128 * 1024
MAX_STYLED_LINE_CHARS = 4096


class ShellOutputFormat(str, Enum):
    """描述经过保守识别的输出结构，不代表进程结果。"""

    TEXT = "text"
    JSON = "json"
    DIFF = "diff"
    TRACEBACK = "traceback"
    LOCATIONS = "locations"


_JSON_TOKEN = re.compile(
    r'"(?:[^"\\\x00-\x1f]|\\.)*"|'
    r'-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|'
    r'\b(?:true|false|null)\b|[{}\[\]:,]'
)
_SEARCH_LOCATION = re.compile(
    r"(?P<path>(?:[A-Za-z]:[\\/])?[^:\r\n]+?):"
    r"(?P<position>[1-9][0-9]*(?::[1-9][0-9]*)?):(?P<body>.*)"
)
_LOCATION_SUMMARY = re.compile(r"^(?P<rows>\d+) (?:location )?rows · (?P<paths>\d+) paths$")
_JSON_SUMMARY = re.compile(r"^(?:JSON(?: (?:object|array))? · )?(?P<count>\d+) (?P<unit>fields|items)$")
_COMPOSED_OMISSION = re.compile(r"^(?:… )?\+(?P<count>\d+) (?P<unit>fields|items|location rows|rows|lines)$")
_LEVEL = r"TRACE|DEBUG|INFO|WARN(?:ING)?|ERROR|FATAL|CRITICAL"
_LOG = re.compile(
    rf"^(?P<time>\d{{4}}-\d{{2}}-\d{{2}}[T ]\d{{2}}:\d{{2}}:\d{{2}}"
    rf"(?:[.,]\d+)?(?:Z|[+-]\d{{2}}:?\d{{2}})?[ \t]+)?"
    rf"(?P<level>\[(?:{_LEVEL})\]|(?:{_LEVEL})(?=[: \t]))(?P<rest>[: \t].*|$)"
)
_TEST_COUNT = re.compile(
    r"(?P<count>\d+)[ \t]+(?P<outcome>passed|failed|skipped|errors?|"
    r"xfailed|xpassed|deselected|warnings?)\b"
)
_TEST_SUMMARY = re.compile(
    r"^(?:=+[ \t]*)?\d+[ \t]+(?:passed|failed|skipped|errors?|"
    r"xfailed|xpassed|deselected|warnings?)"
    r"(?:,[ \t]+\d+[ \t]+(?:passed|failed|skipped|errors?|"
    r"xfailed|xpassed|deselected|warnings?))*"
    r"(?:[ \t]+in[ \t]+\d+(?:\.\d+)?s)?(?:[ \t]*=+)?$"
)
_TEST_DETAIL = re.compile(
    r"^(FAILED|ERROR|PASSED|SKIPPED)([ \t]+)(\S+::\S+)(.*)$"
)
_EXCEPTION = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Warning)|KeyboardInterrupt|SystemExit)(:.*)?$")
_LOCATION = re.compile(r'^([ \t]*File )("[^"]+")([, ]+line )(\d+)(.*)$')
_OMITTED = re.compile(r"^… \+\d+ lines(?: \(ctrl \+ t to view transcript\))?$")


def _invalid_json_constant(value: str) -> None:
    """拒绝非标准 JSON 常量。"""
    raise ValueError(f"invalid JSON constant: {value}")


def detect_shell_output(lines: Sequence[str]) -> ShellOutputFormat:
    """只扫描有界、完整的候选文本；过大或不明确时降级为普通文本。"""
    if not lines or len(lines) > MAX_FORMAT_LINES:
        return ShellOutputFormat.TEXT
    size = 0
    first = ""
    has_hunk = False
    has_old = False
    has_new = False
    has_traceback = False
    for line in lines:
        size += len(line) + 1
        if size > MAX_FORMAT_CHARS:
            return ShellOutputFormat.TEXT
        if not first and line.strip():
            first = line.lstrip()
        has_hunk = has_hunk or line.startswith("@@ ")
        has_old = has_old or line.startswith("--- ")
        has_new = has_new or line.startswith("+++ ")
        has_traceback = has_traceback or line.strip() == "Traceback (most recent call last):"

    if (first.startswith("diff --git ") or first.startswith("--- ")) and has_old and has_new and has_hunk:
        return ShellOutputFormat.DIFF
    if first.startswith(("{", "[")):
        try:
            value = json.loads("\n".join(lines), parse_constant=_invalid_json_constant)
        except (ValueError, RecursionError):
            pass
        else:
            if isinstance(value, (dict, list)):
                return ShellOutputFormat.JSON
    if has_traceback:
        return ShellOutputFormat.TRACEBACK
    return ShellOutputFormat.TEXT


def search_location_rows(lines: Sequence[str]) -> tuple[tuple[str, str, str], ...]:
    """仅识别全部由明确文件位置构成的有界结果，不推断搜索工具能力。"""
    if (
        len(lines) < 2 or len(lines) > MAX_FORMAT_LINES
        or sum(len(line) + 1 for line in lines) > MAX_FORMAT_CHARS
    ):
        return ()
    result: list[tuple[str, str, str]] = []
    for line in lines:
        match = _SEARCH_LOCATION.fullmatch(line)
        if not match:
            return ()
        path, position, body = match.groups()
        if (
            path != path.strip()
            or path.startswith(("[", "{", "<", "-"))
            or not ("/" in path or "\\" in path or re.search(r"\.[A-Za-z0-9_+-]{1,12}$", path))
        ):
            return ()
        result.append((path, position, body))
    return tuple(result)


def json_collection_entries(lines: Sequence[str]) -> tuple[str, tuple[str, ...]]:
    """切分已确认 JSON 的顶层成员，保持字符串和数字的原始词法文本。"""
    source = "\n".join(lines).strip()
    if not source or source[0] not in "{[":
        return "", ()
    kind = "fields" if source[0] == "{" else "items"
    depth = 0
    start = 1
    entries: list[str] = []
    for match in _JSON_TOKEN.finditer(source):
        token = match.group()
        if token in ("{", "["):
            depth += 1
            continue
        elif token in ("}", "]"):
            depth -= 1
            if depth != 0:
                continue
        elif token != "," or depth != 1:
            continue
        value = source[start:match.start()].strip()
        if value:
            # JSON 字符串不能含有未转义换行；仅压缩成员间的换行。
            entries.append(" ".join(part.strip() for part in value.split("\n")))
        start = match.end()
        if depth == 0:
            break
    return kind, tuple(entries)


def fit_structured_preview_line(
    line: str,
    *,
    output_format: ShellOutputFormat,
    width: int,
    measure_width: typing.Callable[[str], int] | None = None,
) -> str:
    """先收缩明确的摘要文案，再按显示宽度裁剪，尽量保留数量及单位。"""
    width_of = measure_width or text_display_width
    if width_of(line) <= width:
        return line

    candidates: tuple[str, ...] = ()
    omission = _COMPOSED_OMISSION.fullmatch(line)
    if omission:
        count, unit = omission.group("count", "unit")
        if unit == "location rows":
            unit = "rows"
        candidates = (f"… +{count} {unit}", f"+{count} {unit}")
    elif output_format is ShellOutputFormat.JSON:
        summary = _JSON_SUMMARY.fullmatch(line)
        if summary:
            count, unit = summary.group("count", "unit")
            candidates = (f"JSON · {count} {unit}", f"{count} {unit}")
    elif output_format is ShellOutputFormat.LOCATIONS:
        summary = _LOCATION_SUMMARY.fullmatch(line)
        if summary:
            rows, paths = summary.group("rows", "paths")
            candidates = (f"{rows} rows · {paths} paths", f"{rows} rows")

    for candidate in candidates:
        if width_of(candidate) <= width:
            return candidate
    # 不使用不完整数字冒充摘要；有明确数量的摘要无法容纳时只提示省略。
    if candidates:
        return clip_display_text("…", width=width, measure_width=width_of)
    return clip_display_text(line, width=width, measure_width=width_of)


def _syntax(role: ShellTokenRole, theme: SyntaxTheme) -> TextStyle:
    """复用 Shell 光谱主题，不增加新的颜色所有者。"""
    tone = {
        SyntaxTheme.MOCHA: TerminalThemeTone.DARK,
        SyntaxTheme.LATTE: TerminalThemeTone.LIGHT,
    }.get(theme, TerminalThemeTone.UNKNOWN)
    return shell_syntax_style(role, tone=tone, colors_enabled=theme is not SyntaxTheme.NONE)


def _semantic(role: TerminalSemanticRole, theme: SyntaxTheme, *, bold: bool = False) -> TextStyle:
    """语义前景遵循同一无色约束。"""
    style = semantic_text_style(role, bold=bold)
    return replace(style, foreground=None) if theme is SyntaxTheme.NONE else style


def _outcome_style(outcome: str, theme: SyntaxTheme) -> TextStyle:
    """只按明确级别或测试结果 token 着色。"""
    name = outcome.strip("[]").lower()
    if name in {"failed", "error", "errors", "fatal", "critical", "xpassed"}:
        role = TerminalSemanticRole.FAILURE
    elif name in {"warn", "warning", "warnings", "skipped", "xfailed"}:
        role = TerminalSemanticRole.ATTENTION
    elif name in {"passed"}:
        role = TerminalSemanticRole.SUCCESS
    elif name in {"trace", "debug", "deselected"}:
        role = TerminalSemanticRole.SECONDARY
    else:
        role = TerminalSemanticRole.ACCENT
    return _semantic(role, theme, bold=True)


def shell_output_line_parts(
    line: str,
    *,
    output_format: ShellOutputFormat,
    theme: SyntaxTheme,
    base_style: TextStyle,
) -> tuple[TextSpan, ...]:
    """返回保持文本不变的行片段；调用方负责过滤控制字符和限制宽度。"""
    if not line or len(line) > MAX_STYLED_LINE_CHARS or line.endswith(("…", "...")):
        return (TextSpan(line, base_style),)
    if _OMITTED.fullmatch(line) or _COMPOSED_OMISSION.fullmatch(line):
        return (TextSpan(line, _semantic(TerminalSemanticRole.SECONDARY, theme)),)
    if output_format is ShellOutputFormat.LOCATIONS:
        if _LOCATION_SUMMARY.fullmatch(line) or re.fullmatch(r"\d+ rows", line):
            return (TextSpan(line, _semantic(TerminalSemanticRole.ACCENT, theme)),)
        if line.startswith("  "):
            position, sep, body = line[2:].partition(" · ")
            if sep:
                return (
                    TextSpan("  ", base_style),
                    TextSpan(position, _syntax(ShellTokenRole.NUMBER, theme)),
                    TextSpan(sep + body, base_style),
                )
        return (TextSpan(line, _syntax(ShellTokenRole.PATH, theme)),)
    if output_format is ShellOutputFormat.JSON:
        if _JSON_SUMMARY.fullmatch(line):
            return (TextSpan(line, _semantic(TerminalSemanticRole.ACCENT, theme)),)
        parts: list[TextSpan] = []
        cursor = 0
        for match in _JSON_TOKEN.finditer(line):
            if match.start() > cursor:
                parts.append(TextSpan(line[cursor:match.start()], base_style))
            token = match.group()
            if token.startswith('"'):
                role = (
                    ShellTokenRole.FLAG
                    if line[match.end():].lstrip().startswith(":")
                    else ShellTokenRole.STRING
                )
            elif token in ("true", "false", "null"):
                role = ShellTokenRole.VARIABLE
            elif token[0] in "-0123456789":
                role = ShellTokenRole.NUMBER
            else:
                role = ShellTokenRole.OPERATOR
            parts.append(TextSpan(token, _syntax(role, theme)))
            cursor = match.end()
        if cursor < len(line):
            parts.append(TextSpan(line[cursor:], base_style))
        return tuple(parts) or (TextSpan(line, base_style),)

    if output_format is ShellOutputFormat.DIFF:
        if line.startswith(("diff --git ", "index ", "--- ", "+++ ")):
            style = _syntax(ShellTokenRole.PATH, theme)
        elif line.startswith("@@ "):
            style = _semantic(TerminalSemanticRole.ACCENT, theme, bold=True)
        elif line.startswith("+"):
            style = _semantic(TerminalSemanticRole.SUCCESS, theme)
        elif line.startswith("-"):
            style = _semantic(TerminalSemanticRole.FAILURE, theme)
        else:
            style = base_style
        return (TextSpan(line, style),)

    if output_format is ShellOutputFormat.TRACEBACK:
        if line.strip() == "Traceback (most recent call last):":
            return (TextSpan(line, _semantic(TerminalSemanticRole.ATTENTION, theme, bold=True)),)
        location = _LOCATION.fullmatch(line)
        if location:
            prefix, path, sep, number, tail = location.groups()
            return (
                TextSpan(prefix, base_style),
                TextSpan(path, _syntax(ShellTokenRole.PATH, theme)),
                TextSpan(sep, base_style),
                TextSpan(number, _syntax(ShellTokenRole.NUMBER, theme)),
                TextSpan(tail, base_style),
            )
        exception = _EXCEPTION.fullmatch(line)
        if exception:
            return (
                TextSpan(exception.group(1), _semantic(TerminalSemanticRole.FAILURE, theme, bold=True)),
                TextSpan(exception.group(2) or "", base_style),
            )

    log = _LOG.fullmatch(line)
    if log and (log.group("time") or log.group("level").startswith("[")):
        return (
            TextSpan(log.group("time") or "", _syntax(ShellTokenRole.COMMENT, theme)),
            TextSpan(log.group("level"), _outcome_style(log.group("level"), theme)),
            TextSpan(log.group("rest"), base_style),
        )

    detail = _TEST_DETAIL.fullmatch(line)
    if detail:
        outcome, gap, node, tail = detail.groups()
        return (
            TextSpan(outcome, _outcome_style(outcome, theme)),
            TextSpan(gap, base_style),
            TextSpan(node, _syntax(ShellTokenRole.PATH, theme)),
            TextSpan(tail, base_style),
        )
    if _TEST_SUMMARY.fullmatch(line.strip()):
        parts = []
        cursor = 0
        for match in _TEST_COUNT.finditer(line):
            if match.start() > cursor:
                parts.append(TextSpan(line[cursor:match.start()], base_style))
            parts.append(TextSpan(match.group(), _outcome_style(match.group("outcome"), theme)))
            cursor = match.end()
        if cursor < len(line):
            parts.append(TextSpan(line[cursor:], base_style))
        return tuple(parts)
    return (TextSpan(line, base_style),)


def important_shell_output_line(line: str, output_format: ShellOutputFormat) -> bool:
    """仅返回有明确严重级别、失败测试或堆栈异常的证据行。"""
    if len(line) > MAX_STYLED_LINE_CHARS or output_format in {
        ShellOutputFormat.JSON, ShellOutputFormat.DIFF,
    }:
        return False
    log = _LOG.fullmatch(line)
    if log and (log.group("time") or log.group("level").startswith("[")):
        return log.group("level").strip("[]") in {"ERROR", "FATAL", "CRITICAL"}
    detail = _TEST_DETAIL.fullmatch(line)
    if detail:
        return detail.group(1) in {"FAILED", "ERROR"}
    if _TEST_SUMMARY.fullmatch(line.strip()):
        return any(
            match.group("outcome") in {"failed", "error", "errors", "xpassed"}
            and int(match.group("count")) > 0
            for match in _TEST_COUNT.finditer(line)
        )
    return output_format is ShellOutputFormat.TRACEBACK and bool(_EXCEPTION.fullmatch(line))


def evidence_preview_lines(
    lines: Sequence[str],
    *,
    limit: int,
    output_format: ShellOutputFormat,
) -> tuple[tuple[str, ...], int] | None:
    """为窄轨迹保留首尾和最后一条隐藏的明确异常；不改变输出顺序。"""
    if limit < 5 or len(lines) <= limit or len(lines) > MAX_FORMAT_LINES:
        return None
    retained = limit - 1
    head = retained // 2
    tail = retained - head
    # 仅在常规首尾预览漏掉证据时使用第二个省略标记。
    if any(important_shell_output_line(line, output_format) for line in (*lines[:head], *lines[-tail:])):
        return None
    critical = next((
        index for index in range(len(lines) - tail - 1, head - 1, -1)
        if important_shell_output_line(lines[index], output_format)
    ), None)
    if critical is None:
        return None
    extra = limit - 5
    first_count = 1 + extra // 2
    last_count = 1 + extra - extra // 2
    if critical < first_count or critical >= len(lines) - last_count:
        return None
    before = critical - first_count
    after = len(lines) - last_count - critical - 1
    if before <= 0 or after <= 0:
        return None
    return (
        (
            *lines[:first_count],
            f"… +{before} lines",
            lines[critical],
            f"… +{after} lines",
            *lines[-last_count:],
        ),
        before + after,
    )


def project_output_row_parts(
    line: str,
    rows: tuple[str, ...],
    *,
    output_format: ShellOutputFormat,
    theme: SyntaxTheme,
    base_style: TextStyle,
) -> tuple[tuple[TextSpan, ...], ...]:
    """将逻辑行样式投影到已有物理行；裁剪替换字符时安全降级。"""
    parts = shell_output_line_parts(
        line, output_format=output_format, theme=theme, base_style=base_style,
    )
    if len(parts) == 1 and parts[0].style == base_style:
        return tuple((TextSpan(row, base_style),) for row in rows)
    if not line.startswith("".join(rows)):
        return tuple((TextSpan(row, base_style),) for row in rows)
    result: list[tuple[TextSpan, ...]] = []
    index = 0
    offset = 0
    for row in rows:
        remaining = len(row)
        visible: list[TextSpan] = []
        while remaining and index < len(parts):
            part = parts[index]
            take = min(remaining, len(part.text) - offset)
            if take:
                visible.append(TextSpan(part.text[offset:offset + take], part.style))
            offset += take
            remaining -= take
            if offset == len(part.text):
                index += 1
                offset = 0
        result.append(tuple(visible) or (TextSpan(row, base_style),))
    return tuple(result)


if __name__ == '__main__':
    pass
