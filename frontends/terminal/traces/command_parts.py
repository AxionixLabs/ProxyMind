# -*- coding: utf-8 -*-
# Notes: ==== Mind™ ====

import re

from agent.ports.presentation import (
    TextSpan,
    TextStyle,
)
from frontends.terminal.styles import (
    COMMAND_FLAG_STYLE,
    COMMAND_HEAD_STYLE,
    COMMAND_NUMBER_STYLE,
    COMMAND_OPERATOR_STYLE,
    COMMAND_PATH_STYLE,
    COMMAND_STRING_STYLE,
    COMMAND_STYLE,
)

SHELL_OPERATORS = frozenset({"|", "||", "|&", "&&", "&", ";"})
SHELL_REDIRECTS = frozenset({">", ">>", "<", "<<", ">&", "<&"})
_OPERATOR_TOKENS = tuple(sorted(
    SHELL_OPERATORS | SHELL_REDIRECTS,
    key=lambda token: (-len(token), token),
))


def render_command_parts(command: str) -> list[TextSpan]:
    """按展示语义拆分命令文本，不改变原始字符顺序。"""
    tokens = _command_tokens(command)
    first_word_seen = False
    redirect_target = False

    parts: list[TextSpan] = []

    for token in tokens:
        if not token.strip():
            style = TextStyle()
        elif token in SHELL_OPERATORS:
            style = COMMAND_OPERATOR_STYLE
            first_word_seen = False
            redirect_target = False
        elif token in SHELL_REDIRECTS:
            style = COMMAND_OPERATOR_STYLE
            redirect_target = True
        else:
            style = _word_style(token, head=not first_word_seen and not redirect_target)
            if redirect_target:
                redirect_target = False
            else:
                first_word_seen = True

        parts.append(TextSpan(token, style))

    return parts


def _word_style(token: str, *, head: bool) -> TextStyle:
    """按词的展示位置识别常用语义，不作为 Shell 语法校验。"""
    if token.startswith(("'", '"')):
        inner = token[1:-1] if _is_quoted(token) else token[1:]
        return COMMAND_PATH_STYLE if _looks_like_path(inner) else COMMAND_STRING_STYLE
    if head:
        return COMMAND_PATH_STYLE if _looks_like_path(token) else COMMAND_HEAD_STYLE
    if _is_number(token):
        return COMMAND_NUMBER_STYLE
    if _is_flag(token) or _is_variable(token):
        return COMMAND_FLAG_STYLE
    if _looks_like_path(token):
        return COMMAND_PATH_STYLE
    return COMMAND_STYLE


def _is_variable(token: str) -> bool:
    """识别常见 Shell 变量引用的展示形式。"""
    return bool(re.match(r"^(?:\$[\w{?(]|%[\w]+%|![\w]+!)", token))


def _command_tokens(command: str) -> list[str]:
    """把命令拆成空白、引号字符串、操作符和普通 token。"""
    text = str(command or "")
    tokens: list[str] = []

    index = 0
    while index < len(text):
        char = text[index]

        if char.isspace():
            end = index + 1
            while end < len(text) and text[end].isspace():
                end += 1
            tokens.append(text[index:end])
            index = end
            continue

        if char in {"'", '"'}:
            end = _quoted_end(text, index, char)
            tokens.append(text[index:end])
            index = end
            continue

        operator = _operator_at(text, index)
        if operator:
            tokens.append(operator)
            index += len(operator)
            continue

        end = index + 1
        while end < len(text):
            if text[end].isspace() or text[end] in {"'", '"'} or _operator_at(text, end):
                break
            end += 1
        tokens.append(text[index:end])
        index = end

    return tokens


def _quoted_end(text: str, start: int, quote: str) -> int:
    """返回引号 token 的结束位置；不尝试完整 shell 转义解析。"""
    index = start + 1
    escaped: bool = False

    while index < len(text):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == quote:
            return index + 1
        index += 1

    return len(text)


def _operator_at(text: str, index: int) -> str:
    """返回当前位置的常见 shell 控制符。"""
    for operator in _OPERATOR_TOKENS:
        if text.startswith(operator, index):
            return operator

    return ""


def _is_flag(token: str) -> bool:
    """判断 token 是否为常见命令参数开关。"""
    if not token or token == "-":
        return False

    return bool(re.match(r"^(--?\w[\w\-]*(?:=.*)?|/[A-Za-z][\w\-]*)$", token))


def _is_number(token: str) -> bool:
    """判断 token 是否为数字。"""
    return bool(re.match(r"^[+-]?\d+(\.\d+)?$", token or ""))


def _is_quoted(token: str) -> bool:
    """判断 token 是否为完整引号字符串。"""
    return len(token) >= 2 and token[0] == token[-1] and token[0] in {"'", '"'}


def _looks_like_path(token: str) -> bool:
    """按展示用途粗略识别路径 token。"""
    text = str(token or "").strip()
    if not text:
        return False
    if text in {".", ".."}:
        return True
    if "\\" in text or "/" in text:
        return True
    if re.match(r"^[A-Za-z]:[\\/]", text):
        return True

    return bool(re.search(r"\.[A-Za-z0-9]{1,8}$", text))


if __name__ == '__main__':
    pass
