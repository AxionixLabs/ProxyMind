# -*- coding: utf-8 -*-

"""验证布局分配在极小窗口与常规窗口中的空间不变量。"""

from itertools import product

import pytest
from prompt_toolkit.utils import get_cwidth

from frontends.tui.contracts.menu import (
    MenuFooterCommand,
    MenuFooterHint,
    MenuFooterTone,
    MenuOption,
    MenuPage,
    MenuRequest,
    MenuTextInputMode,
)
from frontends.tui.core.menu import TuiMenu
from frontends.tui.rendering.fragments import fragments_text
from frontends.tui.rendering.menu.surface import question_page_count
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


@pytest.mark.anyio
@pytest.mark.parametrize(("width", "height"), [(20, 1), (24, 3), (32, 6), (40, 8), (88, 14)])
async def test_question_panel_keeps_distinct_labels_and_marker_in_view(width: int, height: int) -> None:
    menu = TuiMenu(
        invalidate=lambda: None, focus_menu=lambda: None, focus_input=lambda: None,
        get_width=lambda: width, get_render_height=lambda: height,
    )
    common = "路径" + "e\u0301" * 100
    options = tuple(
        MenuOption(index, common + suffix, "说明" * (index * 20))
        for index, suffix in enumerate("甲乙丙丁")
    )
    menu.push(MenuRequest(
        title="Question 1/3 (3 unanswered)",
        body=("题干" * 80,), body_wrap=True, options=options,
        compact_title="Question 1/3", page=MenuPage("tab note | enter | ←/→ | esc"),
        footer_hint="tab to add notes | enter to submit answer | ←/→ to navigate questions | esc to cancel",
    ))
    state = menu.state
    assert state is not None
    natural = menu.content_height_for_state(state, width=width)
    for index, suffix in enumerate("甲乙丙丁"):
        state.selected = index
        lines = fragments_text(menu.surface_fragments_for_state(state)).splitlines()
        assert len(lines) <= height
        assert all(get_cwidth(line) <= width for line in lines)
        assert menu.content_height_for_state(state, width=width) == natural
        marker, = (line for line in lines if line.lstrip().startswith("›"))
        assert marker.startswith(f"  › {index + 1}. 路径") and marker.endswith(suffix)
        assert "…" in marker and "…\u0301" not in marker
        if height >= 3:
            assert "1/3" in lines[0]
            assert "题干" in lines[1]
    assert state.request.options[-1].label == common + "丁"
    assert menu.footer_height_for_state(state, width=width) == 0
    menu.cancel()


@pytest.mark.anyio
async def test_question_window_scroll_does_not_shrink_on_last_wrapped_option() -> None:
    menu = TuiMenu(
        invalidate=lambda: None, focus_menu=lambda: None, focus_input=lambda: None,
        get_width=lambda: 46, get_render_height=lambda: 8,
    )
    menu.push(MenuRequest(
        title="Question 1/3 (3 unanswered)", body=("这次先检查搜索面板的哪部分体验？",),
        body_wrap=True, compact_title="Question 1/3", page=MenuPage("enter | esc"),
        options=(
            MenuOption("files", "文件搜索", "核对路径匹配和结果排序"),
            MenuOption("narrow", "窄屏布局", "检查中文截断、光标位置和快捷键提示"),
            MenuOption("keys", "键盘操作", "检查选择、插入和退出"),
            MenuOption("other", "None of the above", "Enter your own answer"),
        ),
    ))
    state = menu.state
    assert state is not None
    for index in (0, 1, 2, 3, 2, 1, 0):
        state.selected = index
        lines = fragments_text(menu.surface_fragments_for_state(state)).splitlines()
        assert len(lines) == 8
        assert any(line.startswith(f"  › {index + 1}. ") for line in lines)
        if index == 0:
            assert lines[-1].endswith("…")
    menu.cancel()


@pytest.mark.anyio
async def test_question_notes_preserve_title_choice_and_visible_cursor_after_resize() -> None:
    width, height = 88, 14
    menu = TuiMenu(
        invalidate=lambda: None, focus_menu=lambda: None, focus_input=lambda: None,
        get_width=lambda: width, get_render_height=lambda: height,
    )
    note = "第一行\n" + "备注" * 100 + "\n最后一行"
    menu.push(MenuRequest(
        title="Question 1/3 (3 unanswered)", compact_title="Question 1/3", page=MenuPage("enter save"),
        body=("请选择版本",), body_wrap=True,
        options=(MenuOption("release", "发布" + "候选" * 50 + "乙"),),
        text_input_mode=MenuTextInputMode.MULTILINE, text_input_max_rows=4,
        search_prompt_prefix="› ", initial_query=note,
    ))
    state = menu.state
    assert state is not None
    for width, height in ((88, 14), (32, 6), (24, 4), (20, 1), (88, 14)):
        surface = menu.surface_fragments_for_state(state)
        lines = fragments_text(surface).splitlines()
        assert len(lines) <= height
        assert sum(style == "[SetCursorPosition]" for style, _ in surface) == 1
        assert lines[-1].strip() == "› 最后一行"
        if height >= 4:
            assert lines[0].strip().startswith("Question 1/3")
            assert lines[1].strip() == "请选择版本"
            assert any(line.startswith("  › 1. 发布") and line.endswith("乙") for line in lines)
    assert state.query == note
    menu.cancel()


@pytest.mark.anyio
async def test_question_card_insets_and_prompt_styles_follow_its_answer_state() -> None:
    menu = TuiMenu(
        invalidate=lambda: None, focus_menu=lambda: None, focus_input=lambda: None,
        get_width=lambda: 52,
    )
    for answered, prompt_style in ((False, "class:tui-menu.question"), (True, "class:tui-menu.body")):
        menu.push(MenuRequest(
            title="Question 1/2 (2 unanswered)", body=("请选择",), body_wrap=True,
            options=(MenuOption("red", "红色"), MenuOption("blue", "蓝色")),
            page=MenuPage("enter", answered=answered, countdown="60s"),
            footer_hint="tab to add notes | enter to submit answer | ←/→ to navigate questions | esc to interrupt",
        ))
        state = menu.state
        assert state is not None
        card = menu.surface_fragments_for_state(state)
        assert (prompt_style, "请选择") in card
        assert ("class:terminal.failure", "60s") in card
        assert fragments_text(card).splitlines() == [
            "  Question 1/2 (2 unanswered) · 60s",
            "  请选择",
            "  ",
            "  › 1. 红色",
            "    2. 蓝色",
            "  ",
            "  tab to add notes | enter to submit answer",
            "  ←/→ to navigate questions | esc to interrupt",
        ]
        assert fragments_text(menu.fragments()) == fragments_text(card)
        menu.cancel()


@pytest.mark.anyio
async def test_question_shortcuts_wrap_at_command_boundaries_and_remain_bottom_aligned() -> None:
    width = 52
    menu = TuiMenu(
        invalidate=lambda: None, focus_menu=lambda: None, focus_input=lambda: None,
        get_width=lambda: width, get_render_height=lambda: 11,
    )
    menu.push(MenuRequest(
        title="Question 1/3", page=MenuPage("tab note | enter | ←/→ | esc", selection_cleared=True),
        body=("Which part should we check first in the search layout?",), body_wrap=True,
        options=(MenuOption("files", "文件搜索"), MenuOption("keys", "键盘操作")),
        footer_tone=MenuFooterTone.KEY_EMPHASIS,
        footer_hint=MenuFooterHint(
            prefix="", separator=" | ", commands=(
                MenuFooterCommand((), "to add notes", ("tab",)),
                MenuFooterCommand((), "to submit answer", ("enter",)),
                MenuFooterCommand((), "to navigate questions", ("←/→",)),
                MenuFooterCommand((), "to interrupt", ("esc",)),
            ),
        ),
    ))
    state = menu.state
    assert state is not None
    for width in (52, 44, 52):
        card = menu.surface_fragments_for_state(state)
        lines = fragments_text(card).splitlines()
        assert len(lines) == 11
        assert "›" not in fragments_text(card)
        assert " ".join(line.strip() for line in lines[1:3]) == state.request.body[0]
        assert lines[-2].endswith(" | enter to submit answer")
        assert lines[-1].startswith("  ←/→ to navigate questions | esc")
        assert [text for style, text in card if style == "class:terminal.primary bold"] == [
            "tab", "enter", "←/→", "esc",
        ]
        assert ("class:tui-menu.footer.secondary", " to submit answer") in card
    menu.cancel()


@pytest.mark.anyio
async def test_smallest_question_card_keeps_four_hanzi_label_and_both_actions() -> None:
    menu = TuiMenu(
        invalidate=lambda: None, focus_menu=lambda: None, focus_input=lambda: None,
        get_width=lambda: 14, get_render_height=lambda: 4,
    )
    menu.push(MenuRequest(
        title="Question 1/3", body=("这次先检查搜索面板的哪部分体验？",), body_wrap=True,
        page=MenuPage("tab note | enter | ←/→ | esc"), options=(MenuOption("files", "文件搜索"),),
        footer_hint="tab to add notes | enter to submit answer", footer_tone=MenuFooterTone.KEY_EMPHASIS,
    ))
    state = menu.state
    assert state is not None
    card = menu.surface_fragments_for_state(state)
    lines = fragments_text(card).splitlines()
    assert lines == [" Q1/3 · 1/3", " 这次先检查搜", " › 1. 文件搜索", " tab | enter"]
    assert max(map(get_cwidth, lines)) == 14
    assert [text for style, text in card if style == "class:terminal.primary bold"] == ["tab", "enter"]
    menu.cancel()


@pytest.mark.anyio
@pytest.mark.parametrize(("width", "height"), ((14, 4), (20, 6), (32, 7), (52, 13)))
async def test_question_pages_keep_every_character_and_reply_control(width: int, height: int) -> None:
    menu = TuiMenu(
        invalidate=lambda: None, focus_menu=lambda: None, focus_input=lambda: None,
        get_width=lambda: width, get_render_height=lambda: height,
    )
    prompt = "开头" + "中文与组合字符e\u0301" * 40 + "末尾"
    menu.push(MenuRequest(
        title="Question 1/1", compact_title="Question 1/1", body=(prompt,), body_wrap=True,
        options=(MenuOption("yes", "确认"), MenuOption("no", "返回")),
        page=MenuPage("enter | esc"), footer_hint="enter to submit answer | esc to interrupt",
    ))
    state = menu.state
    assert state is not None
    count = question_page_count(state, width=width, max_height=height, config=menu._RENDER_CONFIG)
    assert count > 1
    chunks: list[str] = []
    markers: set[int] = set()
    for index in range(count):
        state.question_page = index
        card = menu.surface_fragments_for_state(state)
        chunks.extend(text for style, text in card if style == "class:tui-menu.question")
        lines = fragments_text(card).splitlines()
        assert len(lines) <= height
        assert all(get_cwidth(line) <= width for line in lines)
        assert f"{index + 1}/{count}" in lines[0]
        markers.add(next(i for i, text in enumerate(lines) if "› 1. 确认" in text))
    assert "".join(chunks) == prompt
    assert len(markers) == 1
    menu.cancel()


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
