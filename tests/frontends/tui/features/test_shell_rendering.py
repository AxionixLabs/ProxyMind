# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from unittest.mock import patch

import pytest

from frontends.terminal.capabilities import (
    TerminalCapabilities,
    TerminalTheme,
)
from frontends.terminal.color_support import (
    TerminalColorLevel,
    TerminalColorSupport,
)
from frontends.terminal.highlighting import resolve_syntax_theme
from frontends.terminal.shell_cell import layout_shell_cell
from frontends.terminal.identity import (
    TerminalIdentity,
    TerminalKind,
)
from frontends.terminal.traces.command_parts import (
    ShellDialect,
    render_command_parts,
)
from frontends.tui.core.styles import prompt_style
from frontends.tui.adapters.shell_cell import (
    ShellLiveMotion,
    exec_session_user_shell_block,
)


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
    assert text == (
        "• You ran echo\n  └   first  value\n        second\n"
        "    ✓ Completed · exit 0"
    )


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


@pytest.mark.parametrize(("level", "background"), (
    (TerminalColorLevel.TRUECOLOR, (0, 0, 0)),
    (TerminalColorLevel.TRUECOLOR, (255, 255, 255)),
    (TerminalColorLevel.ANSI256, (0, 0, 0)),
    (TerminalColorLevel.ANSI16, (0, 0, 0)),
    (TerminalColorLevel.NONE, (255, 255, 255)),
))
def test_user_shell_uses_frozen_theme_and_runtime_dialect(level, background) -> None:
    capabilities = TerminalCapabilities(
        identity=TerminalIdentity(TerminalKind.UNKNOWN, "test"),
        color_support=TerminalColorSupport.fixed(level),
        theme=TerminalTheme(background=background),
    )
    command = "Get-Item -Path 'C:\\folder\\'  # note"
    block = exec_session_user_shell_block(
        {
            "command": command,
            "status": "running",
            "runtime_name": "pwsh",
        },
        terminal_width=100,
        terminal_capabilities=capabilities,
    )
    expected = [
        (prompt_style(span.style), span.text)
        for span in render_command_parts(
            command, dialect=ShellDialect.POWERSHELL,
            theme=resolve_syntax_theme(capabilities),
        )
    ]
    assert list(block.fragments[4:4 + len(expected)]) == expected


def test_user_shell_receipt_is_separate_from_output_and_uses_authoritative_duration() -> None:
    block = exec_session_user_shell_block(
        {"command": "pytest -q", "status": "exited", "exit_code": 0,
         "elapsed_ms": 2840, "output_lines": ["32 passed"]},
        terminal_width=80,
    )
    text = "".join(value for _style, value in block.fragments)
    assert text == (
        "• You ran pytest -q\n"
        "  └ 32 passed\n"
        "    ✓ Completed · exit 0 · 2.84s"
    )



def test_live_motion_reuses_layout_and_skips_identical_frames() -> None:
    from frontends.terminal.capabilities import DEGRADED_TERMINAL_CAPABILITIES

    motion = ShellLiveMotion(DEGRADED_TERMINAL_CAPABILITIES)
    snapshot = {"status": "running", "command": "git status", "output_lines": ["ready"]}
    with patch(
        "frontends.tui.adapters.shell_cell.layout_shell_cell",
        wraps=layout_shell_cell,
    ) as layout:
        first = motion.frame(snapshot, terminal_width=80, now=10.0)
        assert first is not None
        for index in range(1, 100):
            assert motion.frame(snapshot, terminal_width=80, now=10 + index * .08) is None
        assert layout.call_count == 1
        # 宽度变化触发布局重建，但可见内容相同时仍应去重。
        assert motion.frame(snapshot, terminal_width=30, now=20) is None
        assert layout.call_count == 2
        assert motion.frame(snapshot, terminal_width=12, now=20.1) is not None
        assert layout.call_count == 3
        newer = {**snapshot, "output_lines": ["new"]}
        assert motion.frame(newer, terminal_width=12, now=21) is not None
        assert layout.call_count == 4


def test_live_motion_uses_sampled_monotonic_clock_and_freezes_completion() -> None:
    from frontends.terminal.capabilities import DEGRADED_TERMINAL_CAPABILITIES

    motion = ShellLiveMotion(DEGRADED_TERMINAL_CAPABILITIES)
    snapshot = {"command": "task", "status": "running", "elapsed_ms": 1200}
    first = motion.frame(snapshot, terminal_width=80, now=10.0)
    assert first is not None
    assert first.fragments[-1][1].endswith("Running · 1.0s")
    assert motion.frame(snapshot, terminal_width=80, now=10.5) is None
    later = motion.frame(snapshot, terminal_width=80, now=11.0)
    assert later is not None
    assert later.fragments[-1][1].endswith("Running · 2.0s")
    done = motion.frame(
        {**snapshot, "status": "exited", "exit_code": 0, "elapsed_ms": 2500},
        terminal_width=80, now=11.5,
    )
    assert done is not None
    assert "Completed · exit 0 · 2.50s" in "".join(text for _, text in done.fragments)


def test_live_motion_truecolor_changes_only_marker_between_clock_ticks() -> None:
    capabilities = TerminalCapabilities(
        identity=TerminalIdentity(TerminalKind.UNKNOWN, "test"),
        color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
        theme=TerminalTheme(background=(0, 0, 0)),
    )
    motion = ShellLiveMotion(capabilities)
    snapshot = {"status": "running", "command": "task", "output_lines": ["ready"]}
    first = motion.frame(snapshot, terminal_width=80, now=10.0)
    second = motion.frame(snapshot, terminal_width=80, now=10.3)
    assert first is not None and second is not None
    assert first.fragments[0][1] == second.fragments[0][1] == "•"
    assert first.fragments[0][0] != second.fragments[0][0]
    assert first.fragments[1:] == second.fragments[1:]



def test_live_motion_missing_clock_reserves_receipt_row_without_fake_duration() -> None:
    from frontends.terminal.capabilities import DEGRADED_TERMINAL_CAPABILITIES

    motion = ShellLiveMotion(DEGRADED_TERMINAL_CAPABILITIES)
    first = motion.frame(
        {"command": "task", "status": "running"},
        terminal_width=80, now=10,
    )
    assert first is not None
    assert first.fragments[-1][1] == "\n    Running"
    assert motion.published_block is first


def test_live_motion_does_not_move_clock_backwards_on_delayed_sample() -> None:
    from frontends.terminal.capabilities import DEGRADED_TERMINAL_CAPABILITIES

    motion = ShellLiveMotion(DEGRADED_TERMINAL_CAPABILITIES)
    first = motion.frame(
        {"command": "task", "status": "running", "elapsed_ms": 5000},
        terminal_width=80, now=10,
    )
    assert first is not None
    delayed = motion.frame(
        {"command": "task", "status": "running", "elapsed_ms": 4000},
        terminal_width=80, now=10.1,
    )
    assert delayed is None
    assert motion.published_block.fragments[-1][1].endswith("5.0s")



def test_user_shell_structured_log_uses_semantic_styles_without_rewriting_text() -> None:
    block = exec_session_user_shell_block(
        {"command": "task", "status": "running", "output_lines": ["[ERROR] failed", "ordinary error count is zero"]},
        terminal_width=80,
    )
    assert "".join(text for _, text in block.fragments) == (
        "• Running task\n  └ [ERROR] failed\n    ordinary error count is zero"
    )
    marker = next(style for style, text in block.fragments if text == "[ERROR]")
    assert "terminal.failure" in marker



@pytest.mark.parametrize(("snapshot", "glyph"), (
    ({"status": "running"}, "•"),
    ({"status": "running", "background": True}, "↗"),
    ({"status": "exited", "exit_code": 0}, "✓"),
    ({"status": "exited", "exit_code": 1}, "×"),
    ({"status": "exited", "exit_code": 130}, "!"),
    ({"status": "exited", "termination_reason": "idle"}, "!"),
    ({"status": "exited"}, "?"),
))
def test_monochrome_manual_shell_marker_matches_receipt(snapshot, glyph):
    capabilities = TerminalCapabilities(
        identity=TerminalIdentity(TerminalKind.UNKNOWN, "test"),
        color_support=TerminalColorSupport.fixed(TerminalColorLevel.NONE),
    )
    for width in (1, 8, 80):
        block = exec_session_user_shell_block(
            {"command": "task", **snapshot}, terminal_width=width,
            terminal_capabilities=capabilities,
        )
        assert block.fragments[0][1] == glyph
