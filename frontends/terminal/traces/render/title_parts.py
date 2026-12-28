# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import re
import typing

from agent.ports.presentation import (
    TextSpan,
    TextStyle,
)
from frontends.terminal.highlighting import SyntaxTheme
from frontends.terminal.styles import (
    ACTION_EDIT_STYLE,
    ACTION_RUN_STYLE,
    ACTION_TOOL_CALL_STYLE,
    ACTION_TERMINAL_STYLE,
    ACTION_TOOL_STYLE,
    DELTA_ADD_STYLE,
    DELTA_REMOVE_STYLE,
    ERROR_DOT_STYLE,
    SUCCESS_DOT_STYLE,
    TOOL_CALLING_DOT_STYLE,
    TITLE_STYLE,
    TraceGlyph,
    trace_glyph,
    PREVIEW_STYLE
)
from ..command_parts import (
    ShellDialect,
    render_command_parts,
)


def title_parts(
    title: str,
    *,
    ok: bool | None,
    part: typing.Callable[[str, TextStyle | None], TextSpan],
    syntax_theme: SyntaxTheme = SyntaxTheme.ANSI,
    shell_dialect: ShellDialect = ShellDialect.AUTO,
) -> list[TextSpan]:
    """把标题里的行数增删摘要拆成可独立着色的片段。"""
    base_style = TITLE_STYLE

    dot_style = (
        TOOL_CALLING_DOT_STYLE
        if ok is None
        else SUCCESS_DOT_STYLE if ok else ERROR_DOT_STYLE
    )

    body = title

    parts: list[TextSpan] = []
    if body.startswith("•"):
        body = body[1:]
        bullet_style = (
            ACTION_TERMINAL_STYLE
            if body.lstrip().startswith("Waited for background terminal")
            else dot_style
        )
        glyph = (
            TraceGlyph.ACTIVE if ok is None
            else TraceGlyph.SUCCESS if ok else TraceGlyph.FAILURE
        )
        if body.lstrip().startswith("Waited for background terminal"):
            glyph = TraceGlyph.ACTIVE
        parts.append(part(trace_glyph(glyph, monochrome=syntax_theme is SyntaxTheme.NONE), bullet_style))
    elif body.startswith("↳ "):
        parts.append(part("↳ ", PREVIEW_STYLE))
        body = body[2:]

    # Shell 标题中的 (+N -N) 属于命令文本，而不是文件编辑摘要。
    if _split_action(body.lstrip())[0] in {"Ran", "Running"}:
        parts.extend(_styled_action_body_parts(
            body, base_style=base_style, part=part,
            syntax_theme=syntax_theme, shell_dialect=shell_dialect,
        ))
        return parts

    match = re.search(r"\(\+(\d+) -(\d+)\)", title)
    if not match:
        if body:
            parts.extend(_styled_action_body_parts(body, base_style=base_style, part=part))
        return parts

    start, end = match.span()

    if title.startswith("•"):
        start = max(0, start - 1)
    end = max(0, end - 1)

    add_count, remove_count = match.groups()

    if start:
        parts.extend(_styled_action_body_parts(body[:start], base_style=base_style, part=part))

    parts.extend([
        part("(", base_style),
        part(f"+{add_count}", DELTA_ADD_STYLE),
        part(" ", base_style),
        part(f"-{remove_count}", DELTA_REMOVE_STYLE),
        part(")", base_style),
    ])
    if end < len(body):
        parts.extend(_styled_action_body_parts(body[end:], base_style=base_style, part=part))

    return parts


def _styled_action_body_parts(
    body: str,
    *,
    base_style: TextStyle,
    part: typing.Callable[[str, TextStyle | None], TextSpan],
    syntax_theme: SyntaxTheme = SyntaxTheme.ANSI,
    shell_dialect: ShellDialect = ShellDialect.AUTO,
) -> list[TextSpan]:
    """把标题动作词拆出来，参数仍保留常规标题色。"""
    if not body:
        return []

    action_style = _action_style_for_body(body)

    if not action_style:
        return _plain_body_parts(body, base_style=base_style, part=part)

    leading_len = len(body) - len(body.lstrip(" "))
    leading = body[:leading_len]
    rest = body[leading_len:]

    action, tail = _split_action(rest)

    parts: list[TextSpan] = []

    if leading:
        leading_style = (
            ACTION_TERMINAL_STYLE
            if action in {
                "Interacted with background terminal",
                "Waited for background terminal",
            }
            else base_style
        )
        parts.append(part(leading, leading_style))
    if action:
        parts.append(part(action, action_style))
    if action in {"Ran", "Running"}:
        parts.extend(_command_tail_parts(
            tail, base_style=base_style, part=part,
            syntax_theme=syntax_theme, shell_dialect=shell_dialect,
        ))
        return parts
    if action in {
        "Waited for background terminal",
        "Interacted with background terminal",
    }:
        if tail:
            parts.append(part(tail, PREVIEW_STYLE))
        return parts
    if tail:
        tail_style = TextStyle() if action in {"Calling", "Called"} else base_style
        parts.extend(_plain_body_parts(tail, base_style=tail_style, part=part))

    return parts


def _command_tail_parts(
    body: str,
    *,
    base_style: TextStyle,
    part: typing.Callable[[str, TextStyle | None], TextSpan],
    syntax_theme: SyntaxTheme,
    shell_dialect: ShellDialect,
) -> list[TextSpan]:
    """把动作词后面的命令拆成独立颜色。"""
    if not body:
        return []

    command_body = body

    leading_len = len(command_body) - len(command_body.lstrip(" "))
    leading = command_body[:leading_len]
    command = command_body[leading_len:]

    parts: list[TextSpan] = []
    if leading:
        parts.append(part(leading, base_style))
    if command:
        parts.extend(render_command_parts(
            command, dialect=shell_dialect, theme=syntax_theme,
        ))

    return parts


def _plain_body_parts(
    body: str,
    *,
    base_style: TextStyle,
    part: typing.Callable[[str, TextStyle | None], TextSpan],
) -> list[TextSpan]:
    """标题正文保持原文本，失败状态由状态点表达。"""
    return [part(body, base_style)]


def _split_action(body: str) -> tuple[str, str]:
    """拆分标题动作前缀和剩余文本。"""
    for action in (
            "Calling",
            "Called",
            "Interacted with background terminal",
            "Waited for background terminal",
    ):
        if body == action:
            return action, ""
        if body.startswith(f"{action} "):
            return action, body[len(action):]

    action, sep, tail = body.partition(" ")
    return action, f"{sep}{tail}" if sep or tail else ""


def _action_style_for_body(
    body: str
) -> TextStyle | None:
    """返回标题动作前缀的弱分类颜色。"""
    text = body.lstrip()

    first, _tail = _split_action(text)

    if first in {"Added", "Applying", "Edited", "Deleted", "Patch"}:
        return ACTION_EDIT_STYLE
    if first in {"Ran", "Running"}:
        return ACTION_RUN_STYLE
    if first in {"Calling", "Called"}:
        return ACTION_TOOL_CALL_STYLE
    if first in {
        "Interacted with background terminal",
        "Waited for background terminal",
    }:
        return ACTION_TERMINAL_STYLE
    if first in {"Resetting", "Tool"}:
        return ACTION_TOOL_STYLE

    return None


if __name__ == '__main__':
    pass
