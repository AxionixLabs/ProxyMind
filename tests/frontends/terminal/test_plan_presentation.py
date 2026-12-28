# -*- coding: utf-8 -*-

from agent.ports.presentation import TextSpan
from agent.application.views import (
    PlanItemView,
    PlanUpdateView,
)
from frontends.terminal.renderers.plan import render_plan_update_view
from frontends.terminal.text_layout import layout_styled_line
from prompt_toolkit.utils import get_cwidth


def test_plan_update_without_explanation_branches_to_first_item() -> None:
    block = render_plan_update_view(PlanUpdateView(
        explanation="",
        items=(
            PlanItemView(step="检查状态", status="in_progress"),
            PlanItemView(step="实现修复", status="pending"),
        ),
    ))

    assert block.plain_text == (
        "• Updated Plan\n"
        "  └ □ 检查状态\n"
        "    □ 实现修复"
    )
    assert "".join(span.text for span in block.spans) == block.plain_text
    item_prefix, item_text = block.spans[2:4]
    assert item_prefix.style.foreground is None
    assert item_text.style.foreground == "ansicyan"


def test_plan_update_wraps_explanation_and_steps_with_hanging_indent() -> None:
    block = render_plan_update_view(
        PlanUpdateView(
            explanation="explanation " * 10,
            items=(PlanItemView(
                step="implement a long plan step " * 6,
                status="in_progress",
            ),),
        ),
        terminal_width=20,
        measure_width=get_cwidth,
    )
    lines = block.plain_text.splitlines()

    assert all(get_cwidth(line) <= 20 for line in lines)
    assert lines[1].startswith("  └ ")
    assert all(line.startswith("    ") for line in lines[2:])


def test_styled_layout_does_not_split_combined_display_units() -> None:
    source = ("👨‍👩‍👧‍👦é") * 4
    spans = layout_styled_line(
        [TextSpan(source)],
        first_prefix=TextSpan("  "),
        continuation_prefix=TextSpan("  "),
        terminal_width=12,
        measure_width=get_cwidth,
        hard=True,
    )
    lines = "".join(span.text for span in spans).splitlines()

    assert all(get_cwidth(line) <= 12 for line in lines)
    assert "".join(line[2:] for line in lines) == source
