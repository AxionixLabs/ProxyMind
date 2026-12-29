# -*- coding: utf-8 -*-

"""验证 TUI 菜单与终端单元格宽度的对齐规则。

这些用例共享同一几何矩阵，维持整体可避免宽字符基准在多个模块漂移。
"""

import asyncio
from types import SimpleNamespace

import pytest

from prompt_toolkit.utils import get_cwidth
from prompt_toolkit.keys import Keys
from metadata import const

from frontends.tui.core.menu import (
    TUI_MENU_STYLE,
    TuiMenu,
)
from frontends.tui.core.keymap import TuiRuntimeKeymap
from frontends.tui.features.conversation import confirm_delete_session
from frontends.tui.core.models import (
    CLOSE_MENU_FOOTER_HINT,
    MenuColumnWidthMode,
    MenuDescriptionLayout,
    MenuEmptyAcceptAction,
    MenuFooterCommand,
    MenuFooterHint,
    MenuOption,
    MenuRequest,
    MenuRowDisplay,
    MenuShortcutAction,
    STANDARD_MENU_FOOTER_HINT,
    MenuTab,
    MenuTextInputMode,
    ViewCompletion,
)


@pytest.mark.anyio
async def test_menu_footer_uses_runtime_keymap_and_skips_unbound_actions() -> None:
    keymap = TuiRuntimeKeymap.from_config({
        "tui": {
            "keymap": {
                "list": {
                    "accept": "f18",
                    "cancel": "f19",
                    "toggle": [],
                },
            },
        },
    })
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 100,
        keymap=keymap.list,
    )
    custom_hint = MenuFooterHint(
        commands=(
            MenuFooterCommand(
                (MenuShortcutAction.TOGGLE, MenuShortcutAction.ACCEPT),
                "to toggle",
            ),
            MenuFooterCommand(
                (MenuShortcutAction.CANCEL,),
                "to close",
            ),
        ),
        separator="; ",
    )

    for hint, expected in (
        (STANDARD_MENU_FOOTER_HINT, "Press f18 to confirm or f19 to go back"),
        (CLOSE_MENU_FOOTER_HINT, "Press f18 or f19 to close"),
        (custom_hint, "Press f18 to toggle; f19 to close"),
    ):
        future = menu.push(MenuRequest(
            title="Keymap footer",
            body=("content",),
            footer_hint=hint,
        ))
        assert menu.state is not None
        footer = menu.footer_fragments()
        assert _fragments_text(footer).strip() == expected
        assert [
            text
            for style, text in footer
            if style == "class:tui-menu.footer.key"
        ] == ["f18", "f19"]
        assert all(
            style == "class:tui-menu.footer.hint"
            for style, text in footer
            if text.strip() and text not in {"f18", "f19"}
        )
        menu.cancel()
        assert await future is None


@pytest.mark.anyio
async def test_mcp_option_details_align_to_restart_width() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 100,
    )
    request = MenuRequest(
        title="External MCP",
        options=(
            MenuOption("start", "start", "启动服务"),
            MenuOption("force", "force", "强制启动"),
            MenuOption("stop", "stop", "停止服务"),
            MenuOption("restart", "restart", "重启服务"),
            MenuOption("status", "status", "查看状态"),
        ),
    )

    task = asyncio.create_task(menu.request(request))
    await asyncio.sleep(0)
    lines = _fragments_text(menu.fragments()).splitlines()[3:]
    separator_columns = [
        get_cwidth(line.split(" · ", 1)[0])
        for line in lines
    ]
    menu.finish(None)
    await task

    assert len(set(separator_columns)) == 1


@pytest.mark.anyio
async def test_menu_rows_fit_terminal_width_with_wide_text() -> None:
    width = 42
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: width,
    )
    request = MenuRequest(
        title="Background Commands",
        status="running=2",
        options=(
            MenuOption(
                "first",
                "python -m example --message 这是一个很长的命令参数",
                "tool pid=12345",
            ),
            MenuOption(
                "second",
                "npm run dev -- --host 127.0.0.1",
                "shell pid=8",
            ),
        ),
    )

    task = asyncio.create_task(menu.request(request))
    await asyncio.sleep(0)
    lines = _fragments_text(menu.fragments()).splitlines()
    menu.finish(None)
    await task

    assert all(get_cwidth(line) <= width for line in lines)
    option_lines = lines[3:]
    assert "…" in option_lines[0]
    assert all(get_cwidth(line) <= width for line in option_lines)


@pytest.mark.anyio
async def test_clipped_catalog_details_share_adaptive_terminal_width() -> None:
    detail = " ".join(
        f"detail-{index}"
        for index in range(30)
    )
    requests = (
        MenuRequest(
            title="Skills",
            row_display=MenuRowDisplay.CLIPPED,
            options=(MenuOption("skill", "review", detail),),
        ),
        MenuRequest(
            title="Resume conversation",
            row_display=MenuRowDisplay.CLIPPED,
            options=(MenuOption("record", "08-05 10:30", detail),),
        ),
    )

    async def option_width(request: MenuRequest, width: int) -> int:
        menu = TuiMenu(
            invalidate=lambda: None,
            focus_menu=lambda: None,
            focus_input=lambda: None,
            get_width=lambda: width,
        )
        task = asyncio.create_task(menu.request(request))
        await asyncio.sleep(0)
        line = _fragments_text(menu.fragments()).splitlines()[2]
        menu.finish(None)
        await task
        return get_cwidth(line)

    narrow = [await option_width(request, 48) for request in requests]
    wide = [await option_width(request, 96) for request in requests]

    assert narrow == [46, 46]
    assert wide == [94, 94]


@pytest.mark.anyio
async def test_selected_menu_option_highlights_only_prefix_and_label() -> None:
    width = 36
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: width,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="External MCP",
        options=(
            MenuOption("start", "start", "启动服务"),
            MenuOption("stop", "stop", "停止服务"),
        ),
    )))
    await asyncio.sleep(0)

    fragments = menu.fragments()
    first_row_start = next(
        index
        for index, (style, _text) in enumerate(fragments)
        if style == "class:tui-menu.selection-marker"
    )
    first_row_end = next(
        index
        for index in range(first_row_start, len(fragments))
        if fragments[index][1] == "\n"
    )
    active_row = fragments[first_row_start:first_row_end]

    menu.finish(None)
    await task

    assert sum(get_cwidth(text) for _style, text in active_row) < width
    assert [style for style, _text in active_row] == [
        "class:tui-menu.selection-marker",
        "class:tui-menu.index.active",
        "class:tui-menu.label.active",
        "class:tui-menu.detail-selected",
    ]
    assert TUI_MENU_STYLE.get_attrs_for_style_str(
        "class:tui-menu.label.active"
    ).bgcolor == ""
    assert TUI_MENU_STYLE.get_attrs_for_style_str(
        "class:tui-menu.detail"
    ).bgcolor == ""
    assert not TUI_MENU_STYLE.get_attrs_for_style_str(
        "class:tui-menu.index"
    ).bold
    assert not TUI_MENU_STYLE.get_attrs_for_style_str(
        "class:tui-menu.label"
    ).bold
    assert TUI_MENU_STYLE.get_attrs_for_style_str(
        "class:tui-menu.label.active"
    ).bold
    marker = TUI_MENU_STYLE.get_attrs_for_style_str(
        "class:tui-menu.selection-marker"
    )
    assert marker.bold and not marker.dim


@pytest.mark.anyio
async def test_archive_confirmation_renders_codex_text_and_spacing() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 100,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Archive this session?",
        body=(
            f"Are you sure? This will archive the current session "
            f"and exit {const.APP_DESC}",
        ),
        footer_hint="Press enter to confirm or esc to go back",
        description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
        options=(
            MenuOption(
                False,
                "No, don't archive",
                "Return to the current session",
            ),
            MenuOption(
                True,
                "Yes, archive and exit",
                "Archive this session now",
            ),
        ),
    )))
    await asyncio.sleep(0)

    assert [
        line.rstrip()
        for line in _fragments_text(menu.fragments()).splitlines()
    ] == [
        "  Archive this session?",
        f"  Are you sure? This will archive the current session "
        f"and exit {const.APP_DESC}",
        "",
        "› 1. No, don't archive      Return to the current session",
        "  2. Yes, archive and exit  Archive this session now",
        "",
        "  Press enter to confirm or esc to go back",
    ]

    menu.finish(None)
    await task


@pytest.mark.anyio
async def test_delete_confirmation_renders_warning_and_default_cancel() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 100,
    )
    task = asyncio.create_task(confirm_delete_session(
        SimpleNamespace(select_menu=menu.request), cid="cid-delete", sid="sid-delete",
    ))
    await asyncio.sleep(0)

    assert [
        line.rstrip()
        for line in _fragments_text(menu.fragments()).splitlines()
    ] == [
        "  Delete this session?",
        "  Cannot be undone. Subagent threads will also be deleted.",
        "",
        "› 1. No, keep this session  Return to the current session",
        "  2. Yes, delete and exit   Permanently delete this session now",
        "",
        "  Press enter to confirm or esc to go back",
    ]

    menu.finish(None)
    await task


def test_menu_style_matches_codex_semantics_without_selected_row_background() -> None:
    title = TUI_MENU_STYLE.get_attrs_for_style_str("class:tui-menu.title")
    status = TUI_MENU_STYLE.get_attrs_for_style_str("class:tui-menu.status")
    label = TUI_MENU_STYLE.get_attrs_for_style_str("class:tui-menu.label")
    detail = TUI_MENU_STYLE.get_attrs_for_style_str("class:tui-menu.detail")
    selected = TUI_MENU_STYLE.get_attrs_for_style_str(
        "class:tui-menu.label.active"
    )

    assert title.bold and not title.dim
    assert status.dim
    assert not label.bold and not label.dim
    assert detail.dim
    assert selected.bold and selected.color == ""
    assert selected.bgcolor == ""


@pytest.mark.anyio
async def test_menu_filters_controls_before_width_calculation() -> None:
    width = 24
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: width,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Devices\x1b]52;c;payload\x1b\\",
        options=(
            MenuOption("device", "id\tdevice", "ready\x1bPprivate\x1b\\"),
        ),
    )))
    await asyncio.sleep(0)

    text = _fragments_text(menu.fragments())
    menu.finish(None)
    await task

    assert "\x1b" not in text
    assert "payload" not in text
    assert "private" not in text
    assert all(get_cwidth(line) <= width for line in text.splitlines())


@pytest.mark.anyio
async def test_menu_normalizes_external_fields_to_single_rows() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Remote\ntitle",
        status="listener\nactive",
        body=("first\nsecond",),
        help_text="Enter\nto view",
        options=(
            MenuOption("message", "Summary\ncontinued", "call\n1"),
        ),
    )))
    await asyncio.sleep(0)

    text = _fragments_text(menu.fragments())
    menu.finish(None)
    await task

    assert text.splitlines() == [
        "  Remote title",
        "  listener active",
        "  Enter to view",
        "  first second",
        "",
        "› 1. Summary continued  call 1",
    ]


@pytest.mark.anyio
async def test_menu_selection_wraps_across_first_and_last_options() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Options",
        options=(
            MenuOption("first", "First"),
            MenuOption("second", "Second"),
            MenuOption("last", "Last"),
        ),
    )))
    await asyncio.sleep(0)

    assert menu.state is not None
    assert menu.state.selected == 0

    menu._move(-1)
    assert menu.state.selected == 2

    menu._move(1)
    assert menu.state.selected == 0

    menu.finish(None)
    await task


@pytest.mark.anyio
async def test_menu_height_caps_visible_options_at_eight_rows() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Tools",
        options=tuple(
            MenuOption(index, f"Option {index}")
            for index in range(12)
        ),
    )))
    await asyncio.sleep(0)

    assert menu.state is not None
    start, visible = menu._visible_options(menu.state)
    assert start == 0
    assert len(visible) == 8
    assert menu.height() == 10

    menu.finish(None)
    await task


@pytest.mark.anyio
async def test_searchable_menu_matches_codex_spacing_and_scroll_boundary() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 100,
    )
    subjects = (
        "客服中台技能skills： 1、新增页面布局格式 2、调整SKILL.md索引结构",
        "docs: optimize app-qa skill",
        "调整技能结构 将页面和操作合并为一个技能文件",
        "Remove AGENTS guide",
        "bug fixes",
        "bug fixes",
        "bug fixes",
        "Initial commit",
        "older commit",
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Select a commit to review",
        searchable=True,
        search_prompt_prefix="",
        search_placeholder="Type to search commits",
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        options=tuple(
            MenuOption(index, subject, search_value=subject)
            for index, subject in enumerate(subjects)
        ),
    )))
    await asyncio.sleep(0)

    for _ in range(7):
        menu._move(1)
    assert menu.state is not None
    assert menu.state.selected == 7
    assert menu.state.scroll_top == 0

    lines = [
        line.rstrip()
        for line in _fragments_text(menu.fragments()).splitlines()
    ]
    assert lines[:3] == [
        "  Select a commit to review",
        "",
        "  Type to search commits",
    ]
    assert lines[3:11] == [
        f"  {subject}"
        for subject in subjects[:7]
    ] + ["› Initial commit"]

    menu._move(1)
    assert menu.state.selected == 8
    assert menu.state.scroll_top == 1
    menu._move(-1)
    assert menu.state.selected == 7
    assert menu.state.scroll_top == 1

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_menu_scrolls_after_actual_last_visible_option() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
        get_render_height=lambda: 5,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Select a commit to review",
        searchable=True,
        search_prompt_prefix="",
        search_placeholder="Type to search commits",
        options=tuple(
            MenuOption(index, f"Commit {index}")
            for index in range(10)
        ),
    )))
    await asyncio.sleep(0)

    assert menu.state is not None
    assert _fragments_text(
        menu.surface_fragments_for_state(menu.state)
    ).splitlines()[3:] == [
        "› Commit 0",
        "  Commit 1",
    ]

    menu._move(1)
    assert menu.state.selected == 1
    assert menu.state.scroll_top == 0
    assert _fragments_text(
        menu.surface_fragments_for_state(menu.state)
    ).splitlines()[3:] == [
        "  Commit 0",
        "› Commit 1",
    ]

    menu._move(1)
    assert menu.state.selected == 2
    assert menu.state.scroll_top == 0
    assert _fragments_text(
        menu.surface_fragments_for_state(menu.state)
    ).splitlines()[3:] == [
        "  Commit 1",
        "› Commit 2",
    ]

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_menu_wrapped_rows_keep_selected_option_in_physical_viewport() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 24,
        get_render_height=lambda: 5,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Options",
        row_display=MenuRowDisplay.WRAPPED,
        options=(
            MenuOption("first", "First option with a long label"),
            MenuOption("second", "Second option with a long label"),
            MenuOption("third", "Third option"),
        ),
    )))
    await asyncio.sleep(0)

    assert menu.state is not None
    menu._move(1)
    lines = _fragments_text(
        menu.surface_fragments_for_state(menu.state)
    ).splitlines()

    assert menu.state.selected == 1
    assert menu.state.scroll_top == 0
    assert lines[:2] == ["  Options", ""]
    assert lines[2].startswith("› 2. Second option")
    assert all("First option" not in line for line in lines[2:])
    assert len(lines) == 5

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_menu_stack_keeps_parent_until_child_finishes() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    child_future = []

    def open_child() -> None:
        child_future.append(menu.push(MenuRequest(
            title="Child",
            options=(MenuOption("done", "Done"),),
        )))

    root_task = asyncio.create_task(menu.request(MenuRequest(
        title="Root",
        options=(MenuOption(
            "open",
            "Open",
            on_select=open_child,
            dismiss_on_select=False,
        ),),
    )))
    await asyncio.sleep(0)

    root_state = menu.state
    menu._choose_index(0)

    assert menu.state is not None
    assert menu.state.request.title == "Child"
    child_state = menu.state
    assert not root_task.done()
    assert len(child_future) == 1

    menu.finish("child")
    assert await child_future[0] == "child"
    assert child_state.completion is ViewCompletion.ACCEPTED
    assert child_state.result == "child"
    assert menu.state is not None
    assert menu.state.request.title == "Root"

    menu.finish("root")
    assert root_state is not None
    assert root_state.completion is ViewCompletion.ACCEPTED
    assert root_state.result == "root"
    assert await root_task == "root"


@pytest.mark.anyio
async def test_menu_child_accept_can_dismiss_marked_parent() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )

    def open_child() -> None:
        menu.push(MenuRequest(
            title="Child",
            options=(MenuOption("done", "Done"),),
        ))

    root_task = asyncio.create_task(menu.request(MenuRequest(
        title="Root",
        options=(MenuOption(
            "open",
            "Open",
            on_select=open_child,
            dismiss_on_select=False,
            dismiss_parent_on_child_accept=True,
        ),),
    )))
    await asyncio.sleep(0)

    root_state = menu.state
    menu._choose_index(0)
    assert menu.state is not None
    assert menu.state.request.title == "Child"
    child_state = menu.state

    menu.finish("done")

    assert not menu.active
    assert root_state is not None
    assert root_state.completion is ViewCompletion.ACCEPTED
    assert child_state.completion is ViewCompletion.ACCEPTED
    assert await root_task == "done"


@pytest.mark.anyio
async def test_menu_bulk_dismiss_returns_zero_when_no_view_id_matches() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Root",
        view_id="root",
        options=(MenuOption("root", "Root"),),
    )))
    await asyncio.sleep(0)

    assert menu.dismiss_views_by_id(("missing", "")) == 0
    assert menu.active

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_menu_child_cancel_clears_parent_completion_marker() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )

    def open_child() -> None:
        menu.push(MenuRequest(
            title="Child",
            options=(MenuOption("done", "Done"),),
        ))

    root_task = asyncio.create_task(menu.request(MenuRequest(
        title="Root",
        options=(MenuOption(
            "open",
            "Open",
            on_select=open_child,
            dismiss_on_select=False,
            dismiss_parent_on_child_accept=True,
        ),),
    )))
    await asyncio.sleep(0)

    root_state = menu.state
    menu._choose_index(0)
    child_state = menu.state
    menu.cancel()

    assert child_state is not None
    assert child_state.completion is ViewCompletion.CANCELLED
    assert root_state is not None
    assert not root_state.dismiss_after_child_accept
    assert menu.state is root_state

    menu.cancel()
    assert root_state.completion is ViewCompletion.CANCELLED
    assert await root_task is None


@pytest.mark.anyio
async def test_menu_close_cancels_every_pending_frame() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )

    def open_child() -> None:
        menu.push(MenuRequest(
            title="Child",
            options=(MenuOption("done", "Done"),),
        ))

    root_task = asyncio.create_task(menu.request(MenuRequest(
        title="Root",
        options=(MenuOption(
            "open",
            "Open",
            on_select=open_child,
            dismiss_on_select=False,
        ),),
    )))
    await asyncio.sleep(0)

    root_state = menu.state
    menu._choose_index(0)
    child_state = menu.state
    await menu.close()

    assert root_state is not None
    assert root_state.completion is ViewCompletion.CANCELLED
    assert child_state is not None
    assert child_state.completion is ViewCompletion.CANCELLED
    assert not menu.active
    assert await root_task is None


@pytest.mark.anyio
async def test_menu_callback_push_does_not_complete_new_child_frame() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )

    def open_child() -> None:
        menu.push(MenuRequest(
            title="Child",
            options=(MenuOption("done", "Done"),),
        ))

    root_task = asyncio.create_task(menu.request(MenuRequest(
        title="Root",
        options=(MenuOption(
            "open",
            "Open",
            on_select=open_child,
        ),),
    )))
    await asyncio.sleep(0)

    root_state = menu.state
    menu._choose_index(0)

    assert root_state is not None
    assert root_state.completion is None
    assert menu.state is not None
    assert menu.state.request.title == "Child"
    assert not root_task.done()

    menu.cancel()
    menu.cancel()
    assert await root_task is None


@pytest.mark.anyio
async def test_searchable_menu_uses_filtered_absolute_indices() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Search",
        searchable=True,
        options=(
            MenuOption("one", "Alpha"),
            MenuOption("two", "Beta"),
            MenuOption("three", "Alphabet"),
        ),
    )))
    await asyncio.sleep(0)

    menu._update_query("alp")
    _start, options = menu._visible_options(menu.state)
    assert [option.value for option in options] == ["one", "three"]
    assert menu.state is not None
    assert menu.state.selected == 0

    menu._choose_index(2)
    assert await task == "three"


@pytest.mark.anyio
async def test_searchable_menu_ctrl_w_removes_previous_query_word() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Search",
        searchable=True,
        options=(MenuOption("one", "Alpha"),),
    )))
    await asyncio.sleep(0)

    menu._update_query("alpha beta  ")
    event = SimpleNamespace(
        key=Keys.ControlW,
        data="\x17",
        key_sequence=(SimpleNamespace(key=Keys.ControlW),),
    )
    assert menu.handle_key_event(event)

    assert menu.state is not None
    assert menu.state.query == "alpha"
    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_searchable_menu_treats_number_keys_as_query_text() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Search",
        searchable=True,
        options=(MenuOption("one", "Item 1"),),
    )))
    await asyncio.sleep(0)

    number = next(
        binding.handler
        for binding in menu.key_bindings.bindings
        if binding.keys == ("1",)
    )
    number(SimpleNamespace(data="1"))

    assert menu.state is not None
    assert menu.state.query == "1"
    assert not task.done()
    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_plain_j_and_k_navigate_only_non_searchable_menus() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Pick",
        options=(
            MenuOption("one", "One"),
            MenuOption("two", "Two"),
        ),
    )))
    await asyncio.sleep(0)
    assert menu.state is not None

    assert menu.handle_key_event(SimpleNamespace(
        key="j",
        data="j",
        key_sequence=(),
    ))
    assert menu.state.selected == 1
    assert menu.handle_key_event(SimpleNamespace(
        key="k",
        data="k",
        key_sequence=(),
    ))
    assert menu.state.selected == 0
    menu.cancel()
    assert await task is None

    search_task = asyncio.create_task(menu.request(MenuRequest(
        title="Search",
        searchable=True,
        options=(MenuOption("one", "One"),),
    )))
    await asyncio.sleep(0)

    assert menu.handle_key_event(SimpleNamespace(
        key="j",
        data="j",
        key_sequence=(),
    ))
    assert menu.handle_key_event(SimpleNamespace(
        key="k",
        data="k",
        key_sequence=(),
    ))
    assert menu.state is not None
    assert menu.state.query == "jk"
    menu.cancel()
    assert await search_task is None


@pytest.mark.anyio
async def test_ctrl_list_aliases_navigate_and_page() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Pick",
        options=tuple(
            MenuOption(str(index), f"Option {index}")
            for index in range(12)
        ),
    )))
    await asyncio.sleep(0)
    assert menu.state is not None

    for key, expected in (
        (Keys.ControlJ, 1),
        (Keys.ControlK, 0),
        (Keys.ControlF, 8),
        (Keys.ControlB, 0),
    ):
        assert menu.handle_key_event(SimpleNamespace(
            key=key,
            data="",
            key_sequence=(SimpleNamespace(key=key),),
        ))
        assert menu.state.selected == expected

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_menu_footer_wraps_and_contributes_to_desired_height() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 24,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Options",
        footer_note="A long note that wraps",
        footer_hint="Press enter to confirm or esc to go back",
        options=(MenuOption("one", "One"),),
    )))
    await asyncio.sleep(0)

    text = _fragments_text(menu.fragments())
    lines = text.splitlines()

    assert "  A long note that wraps" in lines
    assert lines[-2:] == [
        "  Press enter to confirm",
        "  or esc to go back",
    ]
    assert all(get_cwidth(line) <= 24 for line in lines)
    assert menu.height() == len(lines)

    menu.cancel()
    await task


@pytest.mark.anyio
async def test_menu_footer_hint_is_hidden_when_cancellation_is_disabled() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Options",
        footer_note="Status",
        footer_hint="Press enter to confirm or esc to go back",
        allow_cancel=False,
        options=(MenuOption("one", "One"),),
    )))
    await asyncio.sleep(0)

    text = _fragments_text(menu.fragments())
    assert "Status" in text
    assert "Press enter" not in text
    assert menu.height() == 5

    menu.cancel()
    await task


@pytest.mark.anyio
async def test_menu_can_replace_legacy_help_row_with_footer_only() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Options",
        help_text="",
        footer_hint="Press enter to confirm or esc to go back",
        options=(MenuOption("one", "One"),),
    )))
    await asyncio.sleep(0)

    lines = _fragments_text(menu.fragments()).splitlines()

    assert lines == [
        "  Options",
        "",
        "› 1. One",
        "  ",
        "  Press enter to confirm or esc to go back",
    ]
    assert menu.height() == 5

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_menu_ignores_cancel_key_when_cancellation_is_disabled() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Required choice",
        allow_cancel=False,
        options=(MenuOption("one", "One"),),
    )))
    await asyncio.sleep(0)

    handled = menu.handle_key_event(SimpleNamespace(
        key=Keys.Escape,
        key_sequence=(),
        data="",
    ))

    assert handled is False
    assert not task.done()
    menu.finish("one")
    assert await task == "one"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("width", "stacked"),
    ((40, True), (60, False), (100, False)),
)
async def test_menu_stacks_descriptions_only_when_declared_and_narrow(
    width: int,
    stacked: bool,
) -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: width,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Key bindings",
        description_layout=(
            MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW
        ),
        options=(MenuOption(
            "binding",
            "Configure key binding",
            "设置一个较长的快捷键说明，并确保窄终端中的内容不会越界。",
        ),),
    )))
    await asyncio.sleep(0)

    lines = _fragments_text(menu.fragments()).splitlines()
    option_lines = lines[3:]

    assert (len(option_lines) > 1) is stacked
    assert all(get_cwidth(line) <= width for line in lines)
    assert menu.height() == len(lines)

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_clipped_menu_description_remains_single_line() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 40,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Commands",
        row_display=MenuRowDisplay.CLIPPED,
        options=(MenuOption(
            "command",
            "Configure key binding",
            "A description that would stack in the opt-in layout.",
        ),),
    )))
    await asyncio.sleep(0)

    assert len(_fragments_text(menu.fragments()).splitlines()[2:]) == 1

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
@pytest.mark.parametrize("width", [40, 80, 120])
async def test_default_menu_wraps_descriptions_in_aligned_columns(width: int) -> None:
    details = (
        "Agent can read files in the current workspace. Approval is required to edit files or access the internet.",
        "Agent can edit files outside this workspace. 中文宽度 é 👩‍💻 " + "x" * 60,
    )
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: width,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Permissions",
        options=(
            MenuOption("read", "Read Only", details[0]),
            MenuOption("full", "Full Access", details[1], is_current=True),
        ),
    )))
    await asyncio.sleep(0)
    try:
        fragments = menu.fragments()
        lines = _fragments_text(fragments).splitlines()
        starts = [i for i, line in enumerate(lines) if ". " in line[:5]]
        assert len(starts) == 2
        column = lines[starts[0]].index("Agent")
        assert lines[starts[1]].index("Agent") == column
        for index, start in enumerate(starts):
            end = starts[index + 1] if index + 1 < len(starts) else len(lines)
            rows = lines[start:end]
            assert "".join("".join(row[column:] for row in rows).split()) == "".join(details[index].split())
            assert all(row.startswith(" " * column) for row in rows[1:])
        assert all(get_cwidth(line) <= width for line in lines)
        assert menu.height() == len(lines)
        assert all(
            "…" not in text for style, text in fragments
            if style.startswith("class:tui-menu.detail")
        )
    finally:
        menu.cancel()
        assert await task is None


@pytest.mark.anyio
async def test_searchable_menu_bracketed_paste_is_single_line_query() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Search",
        searchable=True,
        options=(MenuOption("one", "Alpha"),),
    )))
    await asyncio.sleep(0)

    paste = next(
        binding.handler
        for binding in menu.key_bindings.bindings
        if binding.keys == (Keys.BracketedPaste,)
    )
    paste(SimpleNamespace(data="alpha\nbeta"))

    assert menu.state is not None
    assert menu.state.query == "alpha beta"
    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_searchable_menu_dims_placeholder_but_not_query() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Search",
        searchable=True,
        search_placeholder="Type to filter",
        options=(MenuOption("one", "Alpha"),),
    )))
    await asyncio.sleep(0)

    assert (
        "class:tui-menu.search.placeholder",
        "Type to filter",
    ) in menu.fragments()

    menu._update_query("alpha")
    assert ("class:tui-menu.search", "alpha") in menu.fragments()

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_current_and_selected_detail_are_rendered_for_active_option() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Model",
        options=(MenuOption(
            "model",
            "gpt",
            "available",
            selected_detail="selected",
            is_current=True,
        ),),
    )))
    await asyncio.sleep(0)

    text = _fragments_text(menu.fragments())
    menu.cancel()
    await task

    assert "gpt (current)" in text
    assert "selected" in text
    assert "available" not in text


@pytest.mark.anyio
async def test_menu_initial_selection_prefers_current_then_default() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Model",
        selected=1,
        options=(
            MenuOption("default", "Default", is_default=True),
            MenuOption("requested", "Requested"),
            MenuOption("current", "Current", is_current=True),
        ),
    )))
    await asyncio.sleep(0)

    assert menu.state is not None
    assert menu.state.selected == 2
    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_menu_refresh_preserves_selected_option_by_value() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Refresh",
        view_id="refresh",
        options=(
            MenuOption("one", "One"),
            MenuOption("two", "Two"),
            MenuOption("three", "Three"),
        ),
    )))
    await asyncio.sleep(0)

    menu._move(1)
    assert menu.state is not None
    assert menu.state.request.options[menu.state.selected].value == "two"

    assert menu.replace_present_if_id(
        "refresh",
        MenuRequest(
            title="Refresh",
            view_id="refresh",
            options=(
                MenuOption("three", "Three"),
                MenuOption("two", "Two"),
                MenuOption("one", "One"),
            ),
        ),
    )
    assert menu.state is not None
    assert menu.state.selected == 1

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_menu_view_generation_is_monotonic_across_refreshes() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Generation",
        view_id="generation",
        options=(MenuOption("one", "One"),),
    )))
    await asyncio.sleep(0)

    assert menu.state is not None
    assert menu.state.request.generation == 1
    assert menu.replace_present_if_id(
        "generation",
        MenuRequest(
            title="Generation",
            view_id="generation",
            options=(MenuOption("one", "One"),),
        ),
    )
    assert menu.state is not None
    assert menu.state.request.generation == 2
    assert not menu.replace_present_if_id(
        "generation",
        MenuRequest(
            title="Stale",
            view_id="generation",
            generation=1,
            options=(MenuOption("one", "One"),),
        ),
    )
    assert menu.state.request.title == "Generation"

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_all_disabled_menu_enter_cancels_without_accepting() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Unavailable",
        options=(
            MenuOption("one", "One", disabled=True, disabled_reason="Busy"),
            MenuOption("two", "Two", disabled=True, disabled_reason="Busy"),
        ),
    )))
    await asyncio.sleep(0)

    text = _fragments_text(menu.fragments())
    enter = next(
        binding.handler
        for binding in menu.key_bindings.bindings
        if binding.keys == (Keys.ControlM,)
    )
    enter(None)

    assert "›" not in text
    assert await task is None
    assert menu.state is None


@pytest.mark.anyio
async def test_number_key_chooses_nth_enabled_filtered_option() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Options",
        options=(
            MenuOption("disabled", "Disabled", disabled=True),
            MenuOption("one", "One"),
            MenuOption("two", "Two"),
        ),
    )))
    await asyncio.sleep(0)

    choose_first = next(
        binding.handler
        for binding in menu.key_bindings.bindings
        if binding.keys == ("1",)
    )
    choose_first(None)

    assert await task == "one"


@pytest.mark.anyio
async def test_searchable_menu_hides_number_gutter_like_codex() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Search",
        searchable=True,
        options=(
            MenuOption("one", "One"),
            MenuOption("two", "Two"),
        ),
    )))
    await asyncio.sleep(0)

    lines = _fragments_text(menu.fragments()).splitlines()
    one = next(line for line in lines if "One" in line)
    assert "1. One" not in one
    assert "› One" in one

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_page_and_end_navigation_clamp_before_trailing_disabled_rows() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Paging",
        options=tuple(
            MenuOption(
                str(index),
                f"Row {index}",
                disabled=index >= 8,
            )
            for index in range(10)
        ),
    )))
    await asyncio.sleep(0)

    menu._move(menu.VISIBLE_ROWS)
    assert menu.state is not None
    assert menu.state.selected == 7

    menu._set_selection(9, direction=-1)
    assert menu.state.selected == 7

    menu._move(-menu.VISIBLE_ROWS)
    assert menu.state.selected == 0

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_disabled_reason_uses_disabled_gutter_and_enabled_numbering() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Options",
        options=(
            MenuOption(
                "blocked",
                "Blocked",
                disabled_reason="Busy",
                disabled_gutter_marker="×",
            ),
            MenuOption("available", "Available"),
        ),
    )))
    await asyncio.sleep(0)

    lines = _fragments_text(menu.fragments()).splitlines()
    blocked = next(line for line in lines if "Blocked" in line)
    available = next(line for line in lines if "Available" in line)
    assert "×" in blocked
    assert "1." not in blocked
    assert "› 1. Available" in available
    assert menu.state is not None
    assert menu.state.selected == 1

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_menu_tabs_reset_query_selection_and_footer_hint() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Pick",
        searchable=True,
        tabs=(
            MenuTab(
                "first",
                "First",
                options=(MenuOption("alpha", "Alpha"),),
                footer_hint="First hint",
            ),
            MenuTab(
                "second",
                "Second",
                options=(MenuOption("beta", "Beta"),),
                footer_hint="Second hint",
            ),
        ),
    )))
    await asyncio.sleep(0)

    menu.handle_key_event(SimpleNamespace(key="b", data="b"))
    assert menu.state is not None
    assert menu.state.query == "b"
    menu.handle_key_event(SimpleNamespace(key="right", data=""))

    assert menu.active_tab_id() == "second"
    assert menu.state is not None
    assert menu.state.query == ""
    assert menu.state.selected == 0
    text = _fragments_text(menu.fragments())
    assert "[Second]" in text
    assert "Beta" in text
    assert "First hint" not in text
    assert "Second hint" in text

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "mode",
    (
        MenuColumnWidthMode.AUTO_VISIBLE,
        MenuColumnWidthMode.AUTO_ALL_ROWS,
        MenuColumnWidthMode.FIXED,
    ),
)
async def test_menu_column_width_modes_keep_rendered_rows_within_width(
    mode: MenuColumnWidthMode,
) -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 40,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Columns",
        column_width_mode=mode,
        options=(
            MenuOption("short", "Short", detail="small"),
            MenuOption("long", "A much longer label", detail="description"),
        ),
    )))
    await asyncio.sleep(0)

    lines = _fragments_text(menu.fragments()).splitlines()
    assert all(get_cwidth(line) <= 40 for line in lines)
    expected_label = "Sho…" if mode is MenuColumnWidthMode.FIXED else "Short"
    assert any(expected_label in line for line in lines)
    expected_long_label = "A m…" if mode is MenuColumnWidthMode.FIXED else "A much"
    assert any(expected_long_label in line for line in lines)

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("width", "menu_request", "expected"),
    (
        (
            40,
            MenuRequest(
                title="Columns",
                description_layout=(
                    MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW
                ),
                options=(
                    MenuOption("one", "Short", detail="这是一个很长的中文描述"),
                    MenuOption("two", "Long label", detail="description"),
                ),
                footer_hint="Press enter",
            ),
            "\n".join((
                "  Columns",
                "",
                "› 1. Short",
                "     这是一个很长的中文描述",
                "  2. Long label",
                "     description",
                "  ",
                "  Press enter",
            )),
        ),
        (
            60,
            MenuRequest(
                title="Options",
                status="ready",
                options=(
                    MenuOption("one", "One", detail="First"),
                    MenuOption(
                        "blocked",
                        "Blocked",
                        disabled_reason="Busy",
                        disabled_gutter_marker="×",
                    ),
                    MenuOption(
                        "two",
                        "Two",
                        detail="Second",
                        is_current=True,
                    ),
                ),
                footer_note="Status",
                footer_hint="Press enter",
            ),
            "\n".join((
                "  Options",
                "  ready",
                "",
                "  1. One            First",
                "  ×  Blocked        Busy",
                "› 2. Two (current)  Second",
                "  ",
                "  Status",
                "  Press enter",
            )),
        ),
        (
            100,
            MenuRequest(
                title="Long menu",
                options=(
                    MenuOption(
                        "first",
                        "First option",
                        detail="A descriptive value",
                    ),
                    MenuOption(
                        "second",
                        "Second option",
                        detail="Another descriptive value",
                    ),
                ),
                footer_note="All options visible",
                footer_hint="Press enter",
            ),
            "\n".join((
                "  Long menu",
                "",
                "› 1. First option   A descriptive value",
                "  2. Second option  Another descriptive value",
                "  ",
                "  All options visible",
                "  Press enter",
            )),
        ),
        (
            60,
            MenuRequest(
                title="Empty",
                body=("No options available",),
                footer_hint="Press enter",
            ),
            "\n".join((
                "  Empty",
                "  No options available",
                "  ",
                "  Press enter",
            )),
        ),
        (
            60,
            MenuRequest(
                title="Disabled",
                options=(
                    MenuOption("a", "A", disabled=True, disabled_reason="Busy"),
                    MenuOption("b", "B", disabled=True),
                ),
                footer_hint="Press enter",
            ),
            "\n".join((
                "  Disabled",
                "",
                "     A  Busy",
                "     B",
                "  ",
                "  Press enter",
            )),
        ),
    ),
)
async def test_menu_text_snapshots_cover_visible_states(
    width: int,
    menu_request: MenuRequest,
    expected: str,
) -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: width,
    )
    task = asyncio.create_task(menu.request(menu_request))
    await asyncio.sleep(0)

    assert _fragments_text(menu.fragments()) == expected

    menu.cancel()
    assert await task is None


def _fragments_text(parts) -> str:
    return "".join(text for _, text in parts)


@pytest.mark.anyio
async def test_menu_input_limit_preserves_suffix_warns_and_never_splits_pasted_units() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 52,
    )
    future = menu.push(MenuRequest(
        title="Note", body=("Choose",),
        text_input_mode=MenuTextInputMode.MULTILINE, text_input_max_length=6,
        initial_query="END", empty_accept_action=MenuEmptyAcceptAction.SUBMIT_QUERY,
        footer_hint="enter to submit answer",
    ))
    state = menu.state
    assert state is not None
    assert menu.handle_key_event(SimpleNamespace(key=Keys.Home))
    assert menu.handle_paste("X👩‍💻")
    assert (state.query, state.query_cursor) == ("XEND", 1)
    assert "Limit 6" in _fragments_text(menu.footer_fragments())
    assert menu.handle_paste("YZ")
    assert "enter to submit" in _fragments_text(menu.footer_fragments())
    assert menu.handle_key_event(SimpleNamespace(key="A", data="A"))
    assert (state.query, state.query_cursor) == ("XYZEND", 3)
    assert "Limit 6" in _fragments_text(menu.footer_fragments())
    assert menu.handle_key_event(SimpleNamespace(key=Keys.ControlH))
    assert "Limit" not in _fragments_text(menu.footer_fragments())
    assert menu.handle_key_event(SimpleNamespace(key=Keys.Enter))
    assert await future == "XYEND"


@pytest.mark.anyio
async def test_menu_direct_input_preserves_joiners_and_deletes_whole_emoji() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 52,
    )
    future = menu.push(MenuRequest(
        title="Note", body=("Choose",), text_input_mode=MenuTextInputMode.MULTILINE,
        empty_accept_action=MenuEmptyAcceptAction.SUBMIT_QUERY,
    ))
    for char in "甲👩‍💻乙":
        assert menu.handle_key_event(SimpleNamespace(key=char, data=char))
    assert not menu.handle_key_event(SimpleNamespace(key="\x00", data="\x00"))
    assert menu.state is not None and menu.state.query == "甲👩‍💻乙"
    assert menu.handle_key_event(SimpleNamespace(key=Keys.Left))
    assert menu.handle_key_event(SimpleNamespace(key=Keys.ControlH))
    assert menu.handle_key_event(SimpleNamespace(key=Keys.Enter))
    assert await future == "甲乙"


@pytest.mark.anyio
async def test_text_input_menu_prefills_edits_and_submits_filename() -> None:
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(MenuRequest(
        title="Save conversation",
        text_input_mode=MenuTextInputMode.SINGLE_LINE,
        initial_query="demo-session.md",
        text_input_gutter="▌",
        search_placeholder="",
        empty_accept_action=MenuEmptyAcceptAction.SUBMIT_QUERY,
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        show_option_gutter=False,
        separate_options=False,
        surface_horizontal_inset=0,
    )))
    await asyncio.sleep(0)

    assert menu.state is not None
    assert menu.state.query == "demo-session.md"
    assert menu.state.query_cursor == len("demo-session.md")
    fragments = menu.fragments()
    gutter_fragments = [
        (style, text)
        for style, text in fragments
        if "tui-menu.input-gutter" in style
    ]
    assert [text for _style, text in gutter_fragments] == ["▌ ", "▌", "▌ "]
    assert any(
        style == "[SetCursorPosition]"
        for style, _text in fragments
    )

    def event(key, data=""):
        return SimpleNamespace(
            key=key,
            data=data,
            key_sequence=(SimpleNamespace(key=key),),
        )

    assert menu.handle_key_event(event(Keys.Home))
    assert menu.handle_key_event(event("X", "X"))
    assert menu.handle_key_event(event(Keys.End))
    assert menu.handle_key_event(event(Keys.ControlH))
    assert menu.handle_key_event(event(Keys.BracketedPaste, "-copy.md"))
    assert menu.handle_key_event(event(Keys.Enter))

    assert await task == "Xdemo-session.m-copy.md"
