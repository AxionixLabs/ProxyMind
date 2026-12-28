# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import re
from collections.abc import Mapping
from enum import Enum

from agent.ports.presentation import TextSpan
from frontends.terminal.highlighting import SyntaxTheme
from frontends.terminal.semantic_styles import (
    ShellTokenRole,
    TerminalThemeTone,
    shell_syntax_style,
)


class ShellDialect(str, Enum):
    """仅用于展示的 Shell 方言，不负责选择执行器。"""
    AUTO = "auto"
    POSIX = "posix"
    POWERSHELL = "powershell"
    CMD = "cmd"


SHELL_OPERATORS = frozenset({"|", "||", "|&", "&&", "&", ";"})
SHELL_REDIRECTS = frozenset({">", ">>", "<", "<<", "<<<", ">&", "<&"})
_OPERATOR_TOKENS = tuple(sorted(
    SHELL_OPERATORS | SHELL_REDIRECTS,
    key=lambda token: (-len(token), token),
))
_REDIRECT_WITH_FD = re.compile(r"\d+(?:>>?|<<?)(?:&)?")
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")


def shell_dialect_from_snapshot(snapshot: Mapping[str, object]) -> ShellDialect:
    """仅从已知的运行时元数据识别方言。"""
    runtime = snapshot.get("runtime")
    name = snapshot.get("runtime_name")
    if isinstance(runtime, dict):
        name = runtime.get("name") or runtime.get("executable") or name
    if not isinstance(name, str):
        return ShellDialect.AUTO
    executable = name.replace("\\", "/").rsplit("/", 1)[-1].casefold()
    executable = executable.removesuffix(".exe")
    if executable in {"pwsh", "powershell"}:
        return ShellDialect.POWERSHELL
    if executable == "cmd":
        return ShellDialect.CMD
    if executable in {"bash", "zsh", "sh", "dash", "ksh", "ash"}:
        return ShellDialect.POSIX
    return ShellDialect.AUTO


def render_command_parts(
    command: str,
    *,
    dialect: ShellDialect = ShellDialect.AUTO,
    theme: SyntaxTheme = SyntaxTheme.ANSI,
) -> list[TextSpan]:
    """将无损 Shell 词法片段映射到共享终端主题。"""
    tone = {
        SyntaxTheme.MOCHA: TerminalThemeTone.DARK,
        SyntaxTheme.LATTE: TerminalThemeTone.LIGHT,
    }.get(theme, TerminalThemeTone.UNKNOWN)
    return [
        TextSpan(text, shell_syntax_style(
            role, tone=tone, colors_enabled=theme is not SyntaxTheme.NONE,
        ))
        for text, role in _command_tokens(command, dialect)
    ]


def _command_tokens(
    text: str,
    dialect: ShellDialect,
) -> list[tuple[str, ShellTokenRole]]:
    """按字符边界拆分命令；不执行、不展开、不改写原文。"""
    parts: list[tuple[str, ShellTokenRole]] = []
    index = 0
    head = True
    redirect_target = False

    while index < len(text):
        char = text[index]
        if char.isspace():
            end = index + 1
            while end < len(text) and text[end].isspace():
                end += 1
            space = text[index:end]
            parts.append((space, ShellTokenRole.SPACE))
            if "\n" in space and not redirect_target:
                head = True
            index = end
            continue

        if (
            char == "#" and dialect in {ShellDialect.POSIX, ShellDialect.POWERSHELL}
        ) or (
            dialect is ShellDialect.CMD and head
            and re.match(r"(?i:rem)(?:\s|$)", text[index:])
        ):
            end = text.find("\n", index)
            end = len(text) if end == -1 else end
            parts.append((text[index:end], ShellTokenRole.COMMENT))
            index = end
            continue

        operator = _operator_at(text, index, dialect, at_boundary=True)
        if operator:
            parts.append((operator, ShellTokenRole.OPERATOR))
            if operator in SHELL_OPERATORS:
                head = True
                redirect_target = False
            else:
                redirect_target = True
            index += len(operator)
            continue

        end = _word_end(text, index, dialect)
        word = text[index:end]
        if (
            head and not redirect_target
            and dialect in {ShellDialect.AUTO, ShellDialect.POSIX}
            and _ASSIGNMENT.match(word)
        ):
            parts.append((word, ShellTokenRole.VARIABLE))
        else:
            parts.extend(_word_parts(
                word, head=head and not redirect_target, dialect=dialect,
            ))
            if redirect_target:
                redirect_target = False
            else:
                head = False
        index = end

    return parts


def _operator_at(
    text: str, index: int, dialect: ShellDialect, *, at_boundary: bool = False,
) -> str:
    """优先识别长操作符和带文件描述符的重定向。"""
    if at_boundary:
        match = _REDIRECT_WITH_FD.match(text, index)
        if match:
            return match.group()
    for operator in _OPERATOR_TOKENS:
        if dialect is ShellDialect.CMD and operator == ";":
            continue
        if text.startswith(operator, index):
            return operator
    return ""


def _quote_chars(dialect: ShellDialect) -> str:
    """返回当前方言可作为引号的字符。"""
    return '"' if dialect is ShellDialect.CMD else "'\""


def _word_end(text: str, start: int, dialect: ShellDialect) -> int:
    """扫描一个词及其内嵌引号与转义，不展开子表达式。"""
    index = start
    while index < len(text):
        char = text[index]
        if char.isspace() or _operator_at(text, index, dialect):
            break
        if char in _quote_chars(dialect):
            index = _quoted_end(text, index, dialect)
            continue
        if _escape_at(text, index, dialect, quote=None):
            index += 2
            continue
        index += 1
    return index


def _escape_at(
    text: str, index: int, dialect: ShellDialect, *, quote: str | None,
) -> bool:
    """仅按已知方言解释转义；未知方言保留 Windows 路径。"""
    if index + 1 >= len(text):
        return False
    char, following = text[index], text[index + 1]
    if dialect is ShellDialect.POSIX:
        return char == "\\" and (
            quote is None or (quote == '"' and following in '\\"$' + chr(96) + "\n")
        )
    if dialect is ShellDialect.POWERSHELL:
        return char == chr(96) and quote != "'"
    if dialect is ShellDialect.CMD:
        return char == "^" and quote is None
    return char == "\\" and quote == '"' and following == '"'


def _quoted_end(text: str, start: int, dialect: ShellDialect) -> int:
    """返回引号结束位置；未闭合引号保留到文本末尾。"""
    quote = text[start]
    index = start + 1
    # 未知方言中的明确 Windows 路径保留反斜杠，不猜测 POSIX 转义。
    quote_dialect = dialect
    if dialect is ShellDialect.AUTO and re.match(
        r"(?:[A-Za-z]:[\\/]|\\\\)", text[index:],
    ):
        quote_dialect = ShellDialect.CMD
    while index < len(text):
        if _escape_at(text, index, quote_dialect, quote=quote):
            index += 2
            continue
        if text[index] == quote:
            if dialect is ShellDialect.POWERSHELL and text[index:index + 2] == quote * 2:
                index += 2
                continue
            return index + 1
        index += 1
    return len(text)


def _word_parts(
    word: str, *, head: bool, dialect: ShellDialect,
) -> list[tuple[str, ShellTokenRole]]:
    """将组合参数的名称、赋值符与值分别着色。"""
    role = _word_role(word, head=head, dialect=dialect)
    if role is ShellTokenRole.FLAG and word.startswith("-") and "=" in word:
        key, separator, value = word.partition("=")
        parts = [(key, role), (separator, ShellTokenRole.OPERATOR)]
        if value:
            value_role = _word_role(value, head=False, dialect=dialect)
            if value_role is ShellTokenRole.FLAG:
                value_role = ShellTokenRole.TEXT
            parts.append((value, value_role))
        return parts
    return [(word, role)]


def _word_role(word: str, *, head: bool, dialect: ShellDialect) -> ShellTokenRole:
    """按位置与表面形式识别词法角色，避免影响真实执行。"""
    if word.startswith(tuple(_quote_chars(dialect))):
        inner = word[1:-1] if word[-1:] == word[:1] else word[1:]
        return ShellTokenRole.PATH if _looks_like_path(inner, dialect=dialect) else ShellTokenRole.STRING
    if _is_variable(word, dialect):
        return ShellTokenRole.VARIABLE
    if head:
        return ShellTokenRole.PATH if _looks_like_path(word, dialect=dialect) else ShellTokenRole.HEAD
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", word):
        return ShellTokenRole.NUMBER
    if re.fullmatch(r"--?[\w-]+(?:=.*)?", word, re.DOTALL):
        return ShellTokenRole.FLAG
    if dialect in {ShellDialect.AUTO, ShellDialect.CMD} and re.fullmatch(r"/[A-Za-z][\w-]*(?::.*)?", word):
        return ShellTokenRole.FLAG
    if _looks_like_path(word, dialect=dialect):
        return ShellTokenRole.PATH
    return ShellTokenRole.TEXT


def _is_variable(word: str, dialect: ShellDialect) -> bool:
    """识别方言中常见的变量引用，不展开其值。"""
    if dialect is not ShellDialect.CMD and re.match(r"^\$(?:[\w{?(#@*!-])", word):
        return True
    return dialect in {ShellDialect.AUTO, ShellDialect.CMD} and bool(
        re.match(r"^(?:%[^%\s]+%|![^!\s]+!)", word)
    )


def _looks_like_path(word: str, *, dialect: ShellDialect) -> bool:
    """按展示用途保守识别路径形式。"""
    if not word:
        return False
    if word in {".", "..", "~"} or "/" in word:
        return True
    if dialect is not ShellDialect.POSIX and "\\" in word:
        return True
    return bool(re.search(r"\.[A-Za-z][A-Za-z0-9_+-]{0,11}$", word))


if __name__ == '__main__':
    pass
