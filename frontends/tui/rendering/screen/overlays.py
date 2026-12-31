# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from prompt_toolkit.utils import get_cwidth

from frontends.tui.contracts.text import FormattedText
from ..fragments import clip_text


def transcript_header_fragments(
    *,
    width: int,
) -> FormattedText:
    """生成完整记录 overlay 的标题行。"""
    render_width = max(0, int(width))
    pattern = ("/ " * ((render_width + 1) // 2))[:render_width]
    title = "/ T R A N S C R I P T"
    if len(title) >= render_width:
        return [("class:transcript.overlay.title", title[:render_width])]
    return [
        ("class:transcript.overlay.title", title),
        ("class:transcript.overlay.rule", pattern[len(title):]),
    ]


def static_pager_header_fragments(
    *,
    width: int,
    title: str
) -> FormattedText:
    """生成静态页面标题行。"""
    render_width = max(0, int(width))
    pattern = ("/ " * ((render_width + 1) // 2))[:render_width]
    heading = clip_text(f"/ {title}", width=render_width)
    heading_width = get_cwidth(heading)

    return [
        ("class:static-pager.title", heading),
        ("class:static-pager.rule", pattern[heading_width:]),
    ]


def static_pager_separator_fragments(
    *,
    width: int,
    percentage: int
) -> FormattedText:
    """生成包含滚动百分比的静态页面分隔线。"""
    render_width = max(0, int(width))

    progress = clip_text(
        f" {max(0, min(100, int(percentage)))}% ",
        width=render_width,
    )

    progress_width = get_cwidth(progress)
    prefix_width = max(0, render_width - progress_width - 1)

    return [
        ("class:static-pager.rule", "─" * prefix_width),
        ("class:static-pager.progress", progress),
        (
            "class:static-pager.rule",
            "─" * max(0, render_width - prefix_width - progress_width),
        ),
    ]


def transcript_separator_fragments(
    *,
    width: int,
    percentage: int
) -> FormattedText:
    """生成包含滚动百分比的完整记录分隔线。"""
    render_width = max(0, int(width))
    progress = f" {percentage}% "
    progress_start = max(0, render_width - len(progress) - 1)

    return [
        ("class:transcript.overlay.rule", "─" * progress_start),
        ("class:transcript.overlay.progress", progress),
        (
            "class:transcript.overlay.rule",
            "─" * max(0, render_width - progress_start - len(progress)),
        ),
    ]


if __name__ == '__main__':
    pass
