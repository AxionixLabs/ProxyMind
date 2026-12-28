# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import pytest

from frontends.terminal.shell_cell import (
    ShellCellState,
    ShellRowKind,
    layout_shell_cell,
    project_shell_execution,
    project_shell_receipt,
    shell_receipt_spans,
)
from frontends.terminal.text_layout import text_display_width


@pytest.mark.parametrize(("snapshot", "state"), (
    ({"status": "running"}, ShellCellState.RUNNING),
    ({"status": "exited", "exit_code": 0}, ShellCellState.SUCCEEDED),
    ({"status": "exited", "exit_code": 1}, ShellCellState.FAILED),
    ({"status": "exited", "exit_code": 130}, ShellCellState.INTERRUPTED),
    ({"status": "exited", "exit_code": -2}, ShellCellState.INTERRUPTED),
    ({"status": "exited"}, ShellCellState.UNKNOWN),
    ({"status": "exited", "exit_code": False}, ShellCellState.UNKNOWN),
    ({"ok": False, "status": "running"}, ShellCellState.FAILED),
))
def test_shell_projection_state_is_based_on_snapshot(snapshot, state) -> None:
    assert project_shell_execution(snapshot).state is state


def test_shell_layout_preserves_head_tail_and_omission_count() -> None:
    view = project_shell_execution({
        "command": "adb logcat",
        "status": "running",
        "output_lines": [f"line {index}" for index in range(70)],
    })
    layout = layout_shell_cell(view, terminal_width=80)
    assert len(layout.rows) == 50
    assert layout.omitted_lines == 21
    assert layout.rows[0].text == "line 0"
    assert layout.rows[-1].text == "line 69"
    assert layout.rows[24].kind is ShellRowKind.OMITTED
    assert layout.rows[24].text == "… +21 lines (ctrl + t to view transcript)"


@pytest.mark.parametrize("width", (1, 5, 12, 40, 80))
def test_shell_layout_respects_narrow_width_and_row_budget(width) -> None:
    view = project_shell_execution({
        "command": "echo 中文",
        "status": "running",
        "output_lines": ["中" * 200, "tail"] * 100,
        "output_lines_dropped": 10,
    })
    layout = layout_shell_cell(view, terminal_width=width, row_limit=7)
    assert len(layout.rows) <= 7
    assert layout.omitted_lines > 0
    assert all(
        text_display_width(row.text) + layout.gutter_width <= width
        for row in layout.rows
    )


def test_shell_layout_preserves_spacing_and_removes_terminal_controls() -> None:
    view = project_shell_execution({
        "command": "echo",
        "status": "exited",
        "exit_code": 0,
        "output_lines": ["  first  value", "\x1b[31mred\x1b[0m"],
    })
    layout = layout_shell_cell(view, terminal_width=80)
    assert tuple(row.text for row in layout.rows) == ("  first  value", "red")
    assert all(row.kind is ShellRowKind.OUTPUT for row in layout.rows)


def test_shell_failure_diagnostic_is_sanitized_and_distinct() -> None:
    view = project_shell_execution({
        "ok": False,
        "command": "echo",
        "reason": "\x1b[31merror\x1b[0m",
    })
    layout = layout_shell_cell(view, terminal_width=80)
    assert layout.rows[0].text == "■ error"
    assert layout.rows[0].kind is ShellRowKind.DIAGNOSTIC


def test_shell_layout_counts_dropped_lines_even_without_retained_output() -> None:
    view = project_shell_execution({
        "status": "running",
        "output_lines_dropped": 7,
    })
    layout = layout_shell_cell(view, terminal_width=80)
    assert layout.omitted_lines == 7
    assert layout.rows[0].kind is ShellRowKind.OMITTED
    assert "+7 lines" in layout.rows[0].text


def test_shell_layout_is_deterministic_and_does_not_mutate_snapshot() -> None:
    snapshot = {"command": "git status", "output_lines": ["  a", "b"]}
    view = project_shell_execution(snapshot)
    first = layout_shell_cell(view, terminal_width=80)
    assert first == layout_shell_cell(view, terminal_width=80)
    assert snapshot == {"command": "git status", "output_lines": ["  a", "b"]}


def test_shell_omission_hint_cannot_grow_when_count_loses_a_digit() -> None:
    view = project_shell_execution({
        "status": "running",
        "output_lines": ["short"] * 1000,
    })
    layout = layout_shell_cell(view, terminal_width=25, row_limit=2)
    assert len(layout.rows) == 2
    assert layout.omitted_lines == 999
    assert layout.rows[-1].text == "short"


def test_shell_layout_keeps_combining_units_together() -> None:
    view = project_shell_execution({
        "status": "running",
        "output_lines": ["abcd" + "e\u0301" + "f"],
    })
    layout = layout_shell_cell(view, terminal_width=9)
    assert tuple(row.text for row in layout.rows) == ("abcde\u0301", "f")


@pytest.mark.parametrize(("snapshot", "running", "state", "label"), (
    ({"exit_code": 0, "elapsed_ms": 2840}, False, ShellCellState.SUCCEEDED,
     "✓ Completed · exit 0 · 2.84s"),
    ({"exit_code": 1}, False, ShellCellState.FAILED, "× Failed · exit 1"),
    ({"exit_code": 130}, False, ShellCellState.INTERRUPTED, "! Interrupted · exit 130"),
    ({"exit_code": -15, "termination_reason": "expired"}, False,
     ShellCellState.TIMED_OUT, "! Timed out · exit -15"),
    ({"background": True, "elapsed_ms": 100}, True, ShellCellState.DETACHED,
     "↗ Detached"),
    ({"exit_code": False, "elapsed_ms": -1}, False, ShellCellState.UNKNOWN,
     "? Exit unknown"),
))
def test_shell_receipt_reports_only_observed_facts(snapshot, running, state, label) -> None:
    receipt = project_shell_receipt(snapshot, running=running)
    assert receipt.state is state
    text = "".join(span.text for span in shell_receipt_spans(
        receipt, terminal_width=80,
    ))
    assert text == "\n    " + label


def test_live_receipt_never_treats_tool_return_as_process_completion() -> None:
    receipt = project_shell_receipt(
        {"status": "running", "exit_code": 0},
        running=True, tool_ok=True, tool_cost_ms=500,
    )
    assert receipt.state is ShellCellState.RUNNING
    assert receipt.exit_code is None
    assert receipt.tool_cost_ms is None
    assert shell_receipt_spans(receipt, terminal_width=80) == ()


def test_tool_duration_does_not_imply_known_exit_code() -> None:
    receipt = project_shell_receipt({}, running=False, tool_ok=True, tool_cost_ms=400)
    text = "".join(span.text for span in shell_receipt_spans(
        receipt, terminal_width=80,
    ))
    assert text == "\n    ? Exit unknown · tool 400ms"


@pytest.mark.parametrize("width", (1, 5, 12, 20, 40, 80))
def test_receipt_is_width_bounded(width) -> None:
    receipt = project_shell_receipt(
        {"exit_code": -123456, "elapsed_ms": 999999}, running=False,
    )
    text = "".join(span.text for span in shell_receipt_spans(
        receipt, terminal_width=width,
    ))
    assert all(text_display_width(line) <= width for line in text.splitlines())


def test_receipt_separates_execution_timing_from_tool_timing() -> None:
    receipt = project_shell_receipt(
        {"exit_code": 0, "elapsed_ms": 100}, running=False,
        tool_ok=True, tool_cost_ms=500,
    )
    text = "".join(span.text for span in shell_receipt_spans(
        receipt, terminal_width=80,
    ))
    assert text == "\n    ✓ Completed · exit 0 · 100ms"


@pytest.mark.parametrize(("payload", "state"), (
    ({"exit_code": -15, "termination_reason": "expired"}, ShellCellState.TIMED_OUT),
    ({"exit_code": 130}, ShellCellState.INTERRUPTED),
    ({"exit_code": 1}, ShellCellState.FAILED),
))
def test_tool_failure_preserves_specific_process_outcome(payload, state) -> None:
    receipt = project_shell_receipt(payload, running=False, tool_ok=False)
    assert receipt.state is state
