# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import pytest

from frontends.terminal.shell_cell import (
    ShellCellState,
    project_shell_receipt,
    shell_receipt_spans,
)
from frontends.terminal.text_layout import text_display_width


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
