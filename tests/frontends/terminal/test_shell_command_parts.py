# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import pytest

from frontends.terminal.styles import (
    COMMAND_FLAG_STYLE,
    COMMAND_HEAD_STYLE,
    COMMAND_NUMBER_STYLE,
    COMMAND_OPERATOR_STYLE,
    COMMAND_PATH_STYLE,
    COMMAND_STRING_STYLE,
    COMMAND_STYLE,
    COMMAND_VARIABLE_STYLE,
)
from frontends.terminal.highlighting import SyntaxTheme
from frontends.terminal.semantic_styles import ShellTokenRole, shell_syntax_style
from frontends.terminal.traces.command_parts import (
    ShellDialect,
    render_command_parts,
    shell_dialect_from_snapshot,
)


@pytest.mark.parametrize("command", (
    'git  status --short | head -n 2',
    'Get-ChildItem -Path ".\\src" | Where-Object $_.Length',
    'cmd /c echo %PATH%',
    './bin/tool --name=value > out.txt && echo done',
    'echo "unfinished',
    "echo 'a | b'\nls",
    'echo 中文 🛰️',
    '',
))
def test_command_parts_preserve_original_text(command: str) -> None:
    assert "".join(span.text for span in render_command_parts(command)) == command


def test_path_executable_consumes_command_head() -> None:
    spans = render_command_parts("./bin/tool argument | echo done")
    styles = {span.text: span.style for span in spans}
    assert styles["./bin/tool"] == COMMAND_PATH_STYLE
    assert styles["argument"] == COMMAND_STYLE
    assert styles["|"] == COMMAND_OPERATOR_STYLE
    assert styles["echo"] == COMMAND_HEAD_STYLE


def test_redirect_does_not_create_new_command_head() -> None:
    spans = render_command_parts("echo hello >> out.txt tail && next")
    styles = {span.text: span.style for span in spans}
    assert styles[">>"] == COMMAND_OPERATOR_STYLE
    assert styles["out.txt"] == COMMAND_PATH_STYLE
    assert styles["tail"] == COMMAND_STYLE
    assert styles["next"] == COMMAND_HEAD_STYLE


def test_flags_variables_numbers_and_unfinished_quotes() -> None:
    spans = render_command_parts('tool --name=value $env:PATH -2 "unfinished')
    styles = {span.text: span.style for span in spans}
    assert styles["--name"] == COMMAND_FLAG_STYLE
    assert styles["="] == COMMAND_OPERATOR_STYLE
    assert styles["value"] == COMMAND_STYLE
    assert styles["$env:PATH"] == COMMAND_VARIABLE_STYLE
    assert styles["-2"] == COMMAND_NUMBER_STYLE
    assert styles['"unfinished'] == COMMAND_STRING_STYLE


@pytest.mark.parametrize(("dialect", "command"), (
    (ShellDialect.POSIX, "NAME=value ./tool a\\ b 'literal\\' | grep -n 2>&1 # note"),
    (ShellDialect.POWERSHELL, "Get-Item -Path 'C:\\test\\' | Where-Object $_.Length"),
    (ShellDialect.CMD, 'echo a^&b & dir /w "%PATH%"'),
    (ShellDialect.AUTO, 'echo "C:\\Users\\dev\\" --flag="two words"'),
))
def test_dialect_tokenization_is_lossless(dialect, command) -> None:
    assert "".join(span.text for span in render_command_parts(
        command, dialect=dialect,
    )) == command


def test_posix_assignment_escape_redirect_and_comment_roles() -> None:
    command = "MODE=dev ./tool a\\ b 2>&1 | grep -n 4 # note"
    spans = render_command_parts(command, dialect=ShellDialect.POSIX)
    styles = {span.text: span.style for span in spans}
    assert styles["MODE=dev"] == COMMAND_VARIABLE_STYLE
    assert styles["./tool"] == COMMAND_PATH_STYLE
    assert styles["a\\ b"] == COMMAND_STYLE
    assert styles["2>&"] == COMMAND_OPERATOR_STYLE
    assert styles["grep"] == COMMAND_HEAD_STYLE
    assert styles["# note"] == shell_syntax_style(ShellTokenRole.COMMENT)


def test_powershell_doubled_quotes_and_trailing_windows_separator() -> None:
    command = "Write-Output 'it''s fine' 'C:\\folder\\' | Select-Object $_"
    spans = render_command_parts(command, dialect=ShellDialect.POWERSHELL)
    styles = {span.text: span.style for span in spans}
    assert styles["'it''s fine'"] == COMMAND_STRING_STYLE
    assert styles["'C:\\folder\\'"] == COMMAND_PATH_STYLE
    assert styles["Select-Object"] == COMMAND_HEAD_STYLE
    assert styles["$_"] == COMMAND_VARIABLE_STYLE


def test_cmd_caret_and_rem_comment() -> None:
    spans = render_command_parts("echo a^&b & REM example", dialect=ShellDialect.CMD)
    styles = {span.text: span.style for span in spans}
    assert styles["a^&b"] == COMMAND_STYLE
    assert styles["&"] == COMMAND_OPERATOR_STYLE
    assert styles["REM example"] == shell_syntax_style(ShellTokenRole.COMMENT)


def test_unknown_runtime_does_not_assume_a_shell_dialect() -> None:
    assert shell_dialect_from_snapshot({"runtime": {"name": "fish"}}) is ShellDialect.AUTO
    assert shell_dialect_from_snapshot({"runtime": {"executable": "C:\\Program Files\\pwsh.exe"}}) is ShellDialect.POWERSHELL
    assert shell_dialect_from_snapshot({"runtime_name": "/bin/zsh"}) is ShellDialect.POSIX


@pytest.mark.parametrize(("theme", "head_color", "flag_color"), (
    (SyntaxTheme.MOCHA, "#7DE0CD", "#B5A1EC"),
    (SyntaxTheme.LATTE, "#00695C", "#6441A1"),
    (SyntaxTheme.ANSI, COMMAND_HEAD_STYLE.foreground, COMMAND_FLAG_STYLE.foreground),
    (SyntaxTheme.NONE, None, None),
))
def test_shell_theme_preserves_text_and_maps_roles(theme, head_color, flag_color) -> None:
    spans = render_command_parts("git --short", theme=theme)
    assert "".join(span.text for span in spans) == "git --short"
    assert spans[0].style.foreground == head_color
    assert spans[-1].style.foreground == flag_color
    assert spans[0].style.bold
    if theme is SyntaxTheme.NONE:
        assert all(span.style.foreground is None for span in spans)


def test_composite_flags_and_unknown_windows_paths_keep_token_boundaries() -> None:
    command = 'tool "C:\\Users\\dev\\" --name="two words" --count=2'
    spans = render_command_parts(command)
    assert "".join(span.text for span in spans) == command
    styles = {span.text: span.style for span in spans}
    assert styles['"C:\\Users\\dev\\"'] == COMMAND_PATH_STYLE
    assert styles["--name"] == COMMAND_FLAG_STYLE
    assert styles['"two words"'] == COMMAND_STRING_STYLE
    assert styles["--count"] == COMMAND_FLAG_STYLE
    assert styles["2"] == COMMAND_NUMBER_STYLE
