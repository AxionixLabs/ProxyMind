# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from agent.ports.presentation import TextSpan
from .common import (
    _adaptive_result_preview,
    _normalize_preview_lines,
    _trace_preview_from_lines,
)
from .models import TracePreview
from .render import render_tool_trace_parts


def render_generic_tool_result_preview(
    text: typing.Any, *, ok: bool = True, adaptive: bool = True,
) -> TracePreview:
    """基于真实结果内容选择预览策略，不改变工具状态或原始记录。"""
    lines = _normalize_preview_lines(text)
    if not adaptive:
        return _trace_preview_from_lines(lines)
    return _adaptive_result_preview(lines, ok=ok)


def render_generic_tool_result_parts(
    preview: TracePreview,
    *,
    ok: bool
) -> list[TextSpan]:
    """渲染普通工具结果预览片段；不解析工具内部语义。"""
    return render_tool_trace_parts("", preview=preview, ok=ok)


if __name__ == '__main__':
    pass
