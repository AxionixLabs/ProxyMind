# -*- coding: utf-8 -*-
# Notes: ==== Mind™ ====

from frontends.terminal.traces.command_parts import render_command_parts
from frontends.tui.core.styles import prompt_style
from frontends.tui.adapters.shell_cell import exec_session_user_shell_block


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


def test_user_shell_marker_distinguishes_unknown_and_interrupted() -> None:
    unknown = exec_session_user_shell_block(
        {"status": "exited", "command": "task"},
        terminal_width=80,
    )
    interrupted = exec_session_user_shell_block(
        {"status": "exited", "command": "task", "exit_code": 130},
        terminal_width=80,
    )
    assert unknown.fragments[0] == ("class:shell.title.dot", "•")
    assert interrupted.fragments[0] == ("class:terminal.attention", "•")


def test_user_shell_output_roles_separate_diagnostics_and_plain_output() -> None:
    output = exec_session_user_shell_block(
        {"status": "exited", "exit_code": 0, "output_lines": ["ready"]},
        terminal_width=80,
    )
    error = exec_session_user_shell_block(
        {"ok": False, "reason": "unavailable"},
        terminal_width=80,
    )
    assert ("class:shell.stdout", "ready") in output.fragments
    assert ("class:terminal.failure", "■ unavailable") in error.fragments
