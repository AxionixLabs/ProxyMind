# -*- coding: utf-8 -*-
# Notes: ==== Mind™ ====

from frontends.terminal.traces.command_parts import render_command_parts
from frontends.tui.core.styles import prompt_style
from frontends.tui.features.processes import exec_session_user_shell_block


def test_user_shell_title_shares_command_semantic_spans() -> None:
    command = "git status --short | head -n 2"
    block = exec_session_user_shell_block(
        {"command": command, "status": "running"},
        terminal_width=80,
    )
    expected = [
        (prompt_style(span.style), span.text)
        for span in render_command_parts(command)
    ]
    assert list(block.fragments[4:4 + len(expected)]) == expected


def test_user_shell_output_keeps_indentation_and_internal_spacing() -> None:
    block = exec_session_user_shell_block(
        {
            "command": "echo",
            "status": "exited",
            "exit_code": 0,
            "output_lines": ["  first  value", "    second"],
        },
        terminal_width=80,
    )
    text = "".join(value for _style, value in block.fragments)
    assert text == "• You ran echo\n  └   first  value\n        second"


def test_user_shell_failure_reason_cannot_emit_terminal_escapes() -> None:
    block = exec_session_user_shell_block(
        {"command": "echo", "ok": False, "reason": "\x1b[31merror\x1b[0m"},
        terminal_width=80,
    )
    text = "".join(value for _style, value in block.fragments)
    assert "\x1b" not in text
    assert "error" in text
