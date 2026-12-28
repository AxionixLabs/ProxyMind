# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import pytest

from agent.ports.presentation import TextStyle
from frontends.terminal.highlighting import SyntaxTheme
from frontends.terminal.shell_output import (
    ShellOutputFormat,
    detect_shell_output,
    evidence_preview_lines,
    project_output_row_parts,
    shell_output_line_parts,
)
from frontends.terminal.traces.native import render_tool_result_preview

BASE = TextStyle()


def test_kernel_failure_preview_includes_merged_output() -> None:
    output = "Set-Content: Access to the path '保护.txt' is denied."
    preview = render_tool_result_preview("exec_command", {"output": output, "exit_code": 1}, ok=False)
    assert "保护.txt" in preview.screen
    assert "stderr empty" not in preview.full


@pytest.mark.parametrize(("lines", "expected"), (
    (['{"ok": true, "count": 2}'], ShellOutputFormat.JSON),
    (["[", '  {"name": "星云"}', "]"], ShellOutputFormat.JSON),
    (['{"incomplete":'], ShellOutputFormat.TEXT),
    (['{"bad": NaN}'], ShellOutputFormat.TEXT),
    (["hello", '{"ok": true}'], ShellOutputFormat.TEXT),
    (["- ordinary", "+ ordinary"], ShellOutputFormat.TEXT),
    (["diff --git a/a b/a", "--- a/a", "+++ b/a", "@@ -1 +1 @@", "-old", "+new"], ShellOutputFormat.DIFF),
    (["Traceback (most recent call last):", '  File "x.py", line 8, in test', "ValueError: bad"], ShellOutputFormat.TRACEBACK),
))
def test_format_detection_is_conservative(lines, expected) -> None:
    assert detect_shell_output(lines) is expected


@pytest.mark.parametrize("theme", tuple(SyntaxTheme))
@pytest.mark.parametrize(("fmt", "line"), (
    (ShellOutputFormat.JSON, '  "count": -12.5e2, "ok": true, "name": "星云"'),
    (ShellOutputFormat.DIFF, "+new content"),
    (ShellOutputFormat.TRACEBACK, '  File "src/test.py", line 12, in test'),
    (ShellOutputFormat.TEXT, "2026-12-06T12:00:00Z [ERROR] connection lost"),
    (ShellOutputFormat.TEXT, "=== 12 passed, 2 failed in 0.20s ==="),
    (ShellOutputFormat.TEXT, "FAILED tests/test_demo.py::test_run - AssertionError"),
    (ShellOutputFormat.TEXT, "ordinary error count is zero"),
))
def test_styles_preserve_all_characters_and_no_color_mode(fmt, line, theme) -> None:
    parts = shell_output_line_parts(line, output_format=fmt, theme=theme, base_style=BASE)
    assert "".join(span.text for span in parts) == line
    if theme is SyntaxTheme.NONE:
        assert all(span.style.foreground is None for span in parts)
    if line.startswith("ordinary"):
        assert len(parts) == 1 and parts[0].style == BASE


def test_json_key_number_and_string_have_distinct_roles() -> None:
    parts = shell_output_line_parts(
        '"key": "value", "n": 12', output_format=ShellOutputFormat.JSON,
        theme=SyntaxTheme.MOCHA, base_style=BASE,
    )
    styles = {span.text: span.style for span in parts}
    assert styles['"key"'].foreground != styles['"value"'].foreground
    assert styles["12"].foreground != styles['"value"'].foreground


def test_wrapped_projection_keeps_text_and_style_across_physical_rows() -> None:
    line = '[ERROR] message'
    rows = ("[ERR", "OR] ", "message")
    parts = project_output_row_parts(
        line, rows, output_format=ShellOutputFormat.TEXT,
        theme=SyntaxTheme.ANSI, base_style=BASE,
    )
    assert tuple("".join(p.text for p in row) for row in parts) == rows
    assert parts[0][0].style == parts[1][0].style
    assert parts[0][0].style.foreground == "ansired"


def test_over_budget_and_clipped_text_fall_back_safely() -> None:
    assert detect_shell_output(["{}"] * 2001) is ShellOutputFormat.TEXT
    line = "+星" * 3
    rows = ("…",)
    parts = project_output_row_parts(
        line, rows, output_format=ShellOutputFormat.DIFF,
        theme=SyntaxTheme.ANSI, base_style=BASE,
    )
    assert parts[0][0].text == "…"
    assert parts[0][0].style == BASE



def test_evidence_fold_retains_hidden_failure_in_original_order() -> None:
    lines = ["begin", "setup", "work", "[ERROR] timeout", "retry", "cleanup", "done"]
    result = evidence_preview_lines(lines, limit=5, output_format=ShellOutputFormat.TEXT)
    assert result == (
        ("begin", "… +2 lines", "[ERROR] timeout", "… +2 lines", "done"),
        4,
    )


def test_evidence_fold_does_not_treat_json_values_or_visible_errors_as_evidence() -> None:
    lines = ["begin", "[ERROR] visible", "work", "[ERROR] hidden", "retry", "cleanup", "done"]
    assert evidence_preview_lines(lines, limit=5, output_format=ShellOutputFormat.TEXT) is None
    assert evidence_preview_lines(lines, limit=5, output_format=ShellOutputFormat.JSON) is None


def test_truncated_json_line_does_not_highlight_inside_incomplete_string() -> None:
    line = '{"name": "123…'
    parts = shell_output_line_parts(
        line, output_format=ShellOutputFormat.JSON,
        theme=SyntaxTheme.MOCHA, base_style=BASE,
    )
    assert len(parts) == 1 and parts[0].style == BASE



def test_location_parser_handles_windows_paths_without_reordering() -> None:
    from frontends.terminal.shell_output import search_location_rows

    assert search_location_rows([
        r"C:\work\source file.py:12:3:  first",
        r"D:\other\source.py:2:second",
    ]) == (
        (r"C:\work\source file.py", "12:3", "  first"),
        (r"D:\other\source.py", "2", "second"),
    )


@pytest.mark.parametrize("theme", tuple(SyntaxTheme))
def test_composed_output_styles_preserve_text(theme) -> None:
    for fmt, line in (
        (ShellOutputFormat.LOCATIONS, "4 location rows · 2 paths"),
        (ShellOutputFormat.LOCATIONS, "src/a.py"),
        (ShellOutputFormat.LOCATIONS, "  12:4 · value"),
        (ShellOutputFormat.JSON, "JSON object · 6 fields"),
        (ShellOutputFormat.JSON, "… +3 fields"),
    ):
        parts = shell_output_line_parts(line, output_format=fmt, theme=theme, base_style=BASE)
        assert "".join(span.text for span in parts) == line
        if theme is SyntaxTheme.NONE:
            assert all(span.style.foreground is None for span in parts)



@pytest.mark.parametrize(("fmt", "line", "width", "expected"), (
    (ShellOutputFormat.JSON, "JSON object · 123 fields", 10, "123 fields"),
    (ShellOutputFormat.JSON, "JSON array · 12 items", 8, "12 items"),
    (ShellOutputFormat.JSON, "JSON array · 12 items", 3, "…"),
    (ShellOutputFormat.LOCATIONS, "123 location rows · 7 paths", 18, "123 rows · 7 paths"),
    (ShellOutputFormat.LOCATIONS, "123 location rows · 7 paths", 8, "123 rows"),
    (ShellOutputFormat.LOCATIONS, "… +123 location rows", 9, "+123 rows"),
    (ShellOutputFormat.TEXT, "… +123 lines", 10, "+123 lines"),
    (ShellOutputFormat.JSON, '"name": "abcdef"', 6, '"name…'),
))
def test_structured_summary_fits_without_partial_counts(fmt, line, width, expected):
    from frontends.terminal.shell_output import fit_structured_preview_line

    assert fit_structured_preview_line(
        line, output_format=fmt, width=width,
    ) == expected
