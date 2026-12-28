# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from frontends.terminal.text import (
    sanitize_terminal_line,
    sanitize_terminal_text,
)
from frontends.terminal.shell_output import (
    MAX_FORMAT_CHARS,
    MAX_FORMAT_LINES,
    ShellOutputFormat,
    detect_shell_output,
    evidence_preview_lines,
    important_shell_output_line,
    json_collection_entries,
    search_location_rows,
)
from .models import TracePreview

MISSING = object()

MAX_PREVIEW_LINES = 8
SCREEN_PREVIEW_LINES = 5
MAX_PREVIEW_WIDTH = 120
MAX_CODE_PREVIEW_LINES = 48
SCREEN_CODE_PREVIEW_LINES = 18


def _short_text(value: typing.Any, limit: int = 120) -> str:
    """把任意值压缩为单行短文本。"""
    text = sanitize_terminal_line(value)
    if len(text) <= limit:
        return text
    return f"{text[:max(0, limit - 3)]}..."


def _short_line(value: typing.Any, limit: int = 120) -> str:
    """截断单行文本并保留原有空白结构。"""
    text = sanitize_terminal_text(value).rstrip()
    if len(text) <= limit:
        return text
    return f"{text[:max(0, limit - 3)]}..."


def _normalize_preview_lines(value: typing.Any) -> list[str]:
    """把预览内容归一化为按行拆分的文本列表。"""
    text = sanitize_terminal_text(value).strip("\n")
    if not text:
        return []
    lines = text.split("\n")
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end]


def _format_preview_lines(lines: list[str], *, max_lines: int) -> tuple[str, int]:
    """按行数和宽度限制格式化预览文本。"""
    clipped = [
        _short_line(line, MAX_PREVIEW_WIDTH)
        for line in lines[:max_lines]
    ]
    omitted = max(0, len(lines) - max_lines)
    if omitted:
        clipped.append(f"… +{omitted} lines")
    return "\n".join(clipped), omitted


def _format_middle_preview_lines(
    lines: list[str],
    *,
    max_lines: int,
) -> tuple[str, int]:
    """保留头尾并折叠中间行；只处理实际保留的文本。"""
    limit = max(1, int(max_lines))
    if len(lines) <= limit:
        return "\n".join(_short_line(line, MAX_PREVIEW_WIDTH) for line in lines), 0

    retained = limit - 1
    head_count = retained // 2
    tail_count = retained - head_count
    omitted = len(lines) - retained

    # 零尾预算不能使用 [-0:]。
    folded = [
        *(_short_line(line, MAX_PREVIEW_WIDTH) for line in lines[:head_count]),
        f"… +{omitted} lines",
        *(_short_line(line, MAX_PREVIEW_WIDTH) for line in (
            lines[-tail_count:] if tail_count else ()
        )),
    ]
    return "\n".join(folded), omitted


def _preview_text(value: typing.Any, *, max_lines: int = MAX_PREVIEW_LINES) -> str:
    """生成普通文本预览。"""
    screen, _ = _format_preview_lines(_normalize_preview_lines(value), max_lines=max_lines)
    return screen


def _trace_preview_from_lines(lines: list[str]) -> TracePreview:
    """从文本行生成普通轨迹预览。"""
    full, _ = _format_preview_lines(lines, max_lines=MAX_PREVIEW_LINES)
    screen, omitted = _format_preview_lines(lines, max_lines=SCREEN_PREVIEW_LINES)
    return TracePreview(full=full, screen=screen, omitted_lines=omitted)


def _plain_trace_preview_from_lines(lines: list[str]) -> TracePreview:
    """从文本行生成纯文本轨迹预览，不做路径/摘要结构识别。"""
    full, _ = _format_preview_lines(lines, max_lines=MAX_PREVIEW_LINES)
    screen, omitted = _format_preview_lines(lines, max_lines=SCREEN_PREVIEW_LINES)
    return TracePreview(full=full, screen=screen, omitted_lines=omitted, kind="plain")


def _shell_trace_preview_from_lines(
    lines: list[str],
    *,
    kind: str = "text",
    complete: bool = True,
) -> TracePreview:
    """识别完整输出结构并优先保留可能被折叠的明确异常证据。"""
    output_format = detect_shell_output(lines) if complete else ShellOutputFormat.TEXT
    return _structured_trace_preview_from_lines(lines, output_format=output_format, kind=kind)


def _adaptive_result_preview(
    lines: list[str],
    *,
    ok: bool,
    plain_fallback: bool = False,
) -> TracePreview:
    """明确结构使用共享语义预览，未知格式保留既有正文语法。"""
    output_format = detect_shell_output(lines)
    if output_format is ShellOutputFormat.JSON and (
        len(lines) > SCREEN_PREVIEW_LINES or any(len(line) > MAX_PREVIEW_WIDTH for line in lines)
    ):
        unit, entries = json_collection_entries(lines)
        if len(entries) >= 2:
            return _json_collection_preview(unit, entries)
    if output_format is not ShellOutputFormat.TEXT:
        return _structured_trace_preview_from_lines(
            lines, output_format=output_format,
        )
    if ok:
        locations = search_location_rows(lines)
        if locations:
            return _location_collection_preview(locations)

    # 失败时只在明确证据需要保留的情况下改变普通首屏折叠策略。
    if (
        not ok
        and len(lines) <= MAX_FORMAT_LINES
        and sum(len(line) + 1 for line in lines) <= MAX_FORMAT_CHARS
        and (
            evidence_preview_lines(
                lines, limit=SCREEN_PREVIEW_LINES, output_format=output_format,
            ) is not None
            or (
                not any(important_shell_output_line(line, output_format)
                        for line in lines[:SCREEN_PREVIEW_LINES])
                and any(important_shell_output_line(line, output_format)
                        for line in lines[SCREEN_PREVIEW_LINES:])
            )
        )
    ):
        return _structured_trace_preview_from_lines(
            lines, output_format=output_format,
        )
    if plain_fallback:
        return _plain_trace_preview_from_lines(lines)
    return _trace_preview_from_lines(lines)


def _json_collection_preview(unit: str, entries: tuple[str, ...]) -> TracePreview:
    """按顶层成员而非原始换行分配展示预算，不重写完整 JSON。"""
    label = "object" if unit == "fields" else "array"
    summary = f"JSON {label} · {len(entries)} {unit}"

    def compose(limit: int) -> str:
        retained = min(len(entries), limit - 1)
        if retained < len(entries):
            retained -= 1
        rows = [summary, *(_short_line(entry, MAX_PREVIEW_WIDTH) for entry in entries[:retained])]
        if retained < len(entries):
            rows.append(f"… +{len(entries) - retained} {unit}")
        return "\n".join(rows)

    return TracePreview(
        full=compose(MAX_PREVIEW_LINES),
        screen=compose(SCREEN_PREVIEW_LINES),
        shell_format=ShellOutputFormat.JSON,
    )


def _location_collection_preview(
    locations: tuple[tuple[str, str, str], ...],
) -> TracePreview:
    """按连续文件位置分组，重复出现的路径不重排或合并。"""
    summary = f"{len(locations)} location rows · {len({path for path, _, _ in locations})} paths"

    def compose(limit: int) -> tuple[str, int]:
        rows = [summary]
        previous_path = ""
        retained = 0
        for index, (path, position, body) in enumerate(locations):
            new_path = path != previous_path
            needed = 1 + int(new_path)
            reserve = int(index < len(locations) - 1)
            if len(rows) + needed + reserve > limit:
                break
            if new_path:
                rows.append(_short_line(path, MAX_PREVIEW_WIDTH))
            rows.append(_short_line(f"  {position} · {body}", MAX_PREVIEW_WIDTH))
            previous_path = path
            retained += 1
        omitted = len(locations) - retained
        if omitted:
            rows.append(f"… +{omitted} location rows")
        return "\n".join(rows), omitted

    full, _ = compose(MAX_PREVIEW_LINES)
    screen, omitted = compose(SCREEN_PREVIEW_LINES)
    return TracePreview(
        full=full, screen=screen, omitted_lines=omitted,
        shell_format=ShellOutputFormat.LOCATIONS,
    )


def _structured_trace_preview_from_lines(
    lines: list[str],
    *,
    output_format: ShellOutputFormat,
    kind: str = "text",
) -> TracePreview:
    """供 Shell、普通工具及其他执行表面共享结构识别后的折叠。"""
    def preview(limit: int) -> tuple[str, int]:
        evidence = evidence_preview_lines(
            lines, limit=limit, output_format=output_format,
        )
        if evidence is not None:
            rows, omitted = evidence
            return "\n".join(_short_line(row, MAX_PREVIEW_WIDTH) for row in rows), omitted
        return _format_middle_preview_lines(lines, max_lines=limit)

    full, _ = preview(MAX_PREVIEW_LINES)
    screen, omitted = preview(SCREEN_PREVIEW_LINES)

    return TracePreview(
        full=full,
        screen=screen,
        omitted_lines=omitted,
        kind=kind,
        shell_format=output_format,
    )


def _terminal_input_preview_from_lines(lines: list[str]) -> TracePreview:
    """从标准输入行生成终端交互预览。"""
    full, _ = _format_preview_lines(lines, max_lines=MAX_PREVIEW_LINES)
    screen, omitted = _format_preview_lines(lines, max_lines=SCREEN_PREVIEW_LINES)

    return TracePreview(
        full=full,
        screen=screen,
        omitted_lines=omitted,
        kind="terminal_input",
    )


def _trace_code_preview_from_lines(lines: list[str]) -> TracePreview:
    """从代码行生成轨迹预览。"""
    full, _ = _format_preview_lines(lines, max_lines=MAX_CODE_PREVIEW_LINES)
    screen, omitted = _format_preview_lines(lines, max_lines=SCREEN_CODE_PREVIEW_LINES)

    return TracePreview(
        full=full,
        screen=screen,
        omitted_lines=omitted,
        kind="code",
    )


def _result_payload(data: typing.Any) -> dict[str, typing.Any]:
    """从工具结果中提取可用于渲染的 data 载荷。"""
    if not isinstance(data, dict):
        return {}

    results = data.get("results")
    if isinstance(results, list):
        for item in results:
            if not isinstance(item, dict):
                continue
            item_data = item.get("data")
            if isinstance(item_data, dict):
                return item_data

    return data


def _summary_lines(*items: tuple[str, typing.Any]) -> list[str]:
    """把键值对转换为摘要行。"""
    lines: list[str] = []
    for label, value in items:
        if value is None:
            text = ""
        elif isinstance(value, bool):
            text = str(value)
        else:
            text = str(value or "").strip()
        if text:
            lines.append(f"{label}: {text}")
    return lines


if __name__ == '__main__':
    pass
