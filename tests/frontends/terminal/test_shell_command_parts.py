# -*- coding: utf-8 -*-
# Notes: ==== Mind™ ====

import pytest

from frontends.terminal.styles import (
    COMMAND_FLAG_STYLE,
    COMMAND_HEAD_STYLE,
    COMMAND_NUMBER_STYLE,
    COMMAND_OPERATOR_STYLE,
    COMMAND_PATH_STYLE,
    COMMAND_STRING_STYLE,
    COMMAND_STYLE,
)
from frontends.terminal.traces.command_parts import render_command_parts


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
    assert styles["--name=value"] == COMMAND_FLAG_STYLE
    assert styles["$env:PATH"] == COMMAND_FLAG_STYLE
    assert styles["-2"] == COMMAND_NUMBER_STYLE
    assert styles['"unfinished'] == COMMAND_STRING_STYLE
