# -*- coding: utf-8 -*-

"""验证布局分配在极小窗口与常规窗口中的空间不变量。"""

from itertools import product

import pytest

from frontends.tui.rendering.screen.layout import (
    allocate_approval_view_layout,
    allocate_auxiliary_pane_layout,
    allocate_menu_view_layout,
    measure_composer_layout,
    measure_overlay_layout,
)


@pytest.mark.parametrize("popup", (False, True))
def test_composer_budget_preserves_editor_before_decoration(popup: bool) -> None:
    for height, rows, padding, candidates, hint in product(
        range(25), (1, 3, 30), (0, 1, 4), (0, 5, 20), (0, 1, 2),
    ):
        layout = measure_composer_layout(
            available_height=height, input_content_height=rows,
            popup_visible=popup, completion_hint_height=hint,
            completion_candidate_count=candidates, input_surface_padding_height=padding,
            completion_max_height=8,
        )
        assert 0 <= layout.input_stack_height <= height
        assert layout.input_height >= min(1, height)
        assert layout.input_top_padding_height == layout.input_bottom_padding_height
        assert layout.input_top_padding_height <= padding
        if popup:
            assert layout.footer_height == 0
        else:
            assert layout.popup_height == 0


def test_menu_and_approval_reserve_content_instead_of_footer() -> None:
    for height, content, footer, inset in product(
        range(25), (0, 1, 5, 50), (0, 1, 3, 30), (0, 1, 3),
    ):
        menu = allocate_menu_view_layout(
            available_height=height, natural_content_height=content,
            natural_footer_height=footer, vertical_inset=inset,
        )
        approval = allocate_approval_view_layout(
            available_height=height, natural_content_height=content,
            natural_footer_height=footer,
        )
        for layout in (menu, approval):
            assert 0 <= layout.total_height <= height
            assert min(1, height, content) <= layout.content_height <= content
            assert 0 <= layout.footer_height <= footer
        assert menu.top_padding_height == menu.bottom_padding_height
        assert menu.top_padding_height <= inset


def test_normal_window_preserves_existing_spatial_rhythm() -> None:
    composer = measure_composer_layout(
        available_height=23, input_content_height=2, popup_visible=False,
        completion_hint_height=0, completion_candidate_count=0,
        input_surface_padding_height=1, completion_max_height=8,
    )
    assert composer.input_stack_height == 5
    assert composer.footer_height == 1
    menu = allocate_menu_view_layout(
        available_height=15, natural_content_height=6,
        natural_footer_height=1, vertical_inset=1,
    )
    assert menu.total_height == 9
    assert menu.content_height == 6
    auxiliary = allocate_auxiliary_pane_layout(
        available_height=23, composer_height=5, natural_status_height=1,
        natural_process_status_height=1, natural_queued_height=0,
    )
    assert auxiliary.interaction_gap_height == 1



def test_auxiliary_budget_reserves_visible_entry_for_each_surface() -> None:
    for available, composer, status, process, queued in product(
        range(25), (0, 1, 5, 30), (0, 1, 5), (0, 1, 2), (0, 1, 7),
    ):
        layout = allocate_auxiliary_pane_layout(
            available_height=available, composer_height=composer,
            natural_status_height=status, natural_process_status_height=process,
            natural_queued_height=queued,
        )
        remaining = max(0, available - composer)
        heights = (layout.status_height, layout.process_status_height, layout.queued_height)
        naturals = (status, process, queued)
        assert sum(heights) + layout.interaction_gap_height <= remaining
        assert all(0 <= actual <= natural for actual, natural in zip(heights, naturals, strict=True))
        if remaining >= sum(bool(natural) for natural in naturals):
            assert all(actual >= min(1, natural) for actual, natural in zip(heights, naturals, strict=True))
        if remaining >= sum(naturals):
            assert heights == naturals


def test_overlay_preserves_reader_focus_at_every_height() -> None:
    for height, footer in product(range(25), (0, 1, 4, 30)):
        layout = measure_overlay_layout(total_height=height, footer_max_height=footer)
        assert layout.total_height == height
        assert layout.content_height >= min(1, height)
        assert 0 <= layout.header_height <= 1
        assert 0 <= layout.footer_height <= footer
    normal = measure_overlay_layout(total_height=24, footer_max_height=4)
    assert (normal.header_height, normal.content_height, normal.footer_height) == (1, 19, 4)
