# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Hashable
from dataclasses import dataclass
from enum import Enum

from .text import FormattedLine


class MenuDescriptionLayout(str, Enum):
    """描述菜单选项辅助文本的排列方式。"""
    COLUMNS = "columns"
    STACK_BELOW_WHEN_NARROW = "stack_below_when_narrow"


class MenuColumnWidthMode(str, Enum):
    """描述菜单标签列宽的计算范围。"""
    AUTO_VISIBLE = "auto_visible"
    AUTO_ALL_ROWS = "auto_all_rows"
    FIXED = "fixed"


class MenuRowDisplay(str, Enum):
    """描述菜单候选行超出可用宽度时的展示方式。"""
    CLIPPED = "clipped"
    WRAPPED = "wrapped"


class MenuFooterTone(str, Enum):
    """描述菜单页脚说明文字的语义层级。"""
    DEFAULT = "default"
    SECONDARY = "secondary"
    KEY_EMPHASIS = "key_emphasis"


class MenuTextInputMode(str, Enum):
    """描述菜单是否拥有单行或多行文本编辑状态。"""
    NONE = "none"
    SINGLE_LINE = "single_line"
    MULTILINE = "multiline"


class MenuEmptyAcceptAction(str, Enum):
    """描述菜单没有可选结果时确认键的行为。"""
    CANCEL = "cancel"
    IGNORE = "ignore"
    SUBMIT_QUERY = "submit_query"


class MenuShortcutAction(str, Enum):
    """标识菜单 footer 中由 Runtime Keymap 解析的动作。"""
    ACCEPT = "accept"
    CANCEL = "cancel"
    INTERRUPT = "interrupt"
    TOGGLE = "toggle"
    ALTERNATE = "alternate"


@dataclass(frozen=True, slots=True)
class MenuFooterCommand:
    """描述一组等价按键及其 footer 操作说明。"""
    actions: tuple[MenuShortcutAction, ...]
    description: str
    key_labels: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class MenuFooterHint:
    """描述由菜单动作动态生成的 footer。"""
    commands: tuple[MenuFooterCommand, ...]
    prefix: str = "Press "
    separator: str = " or "


MenuFooterValue: typing.TypeAlias = str | MenuFooterHint
MenuRefresh: typing.TypeAlias = typing.Callable[["MenuRequest"], None]

STANDARD_MENU_FOOTER_HINT: typing.Final[MenuFooterHint] = MenuFooterHint(
    commands=(
        MenuFooterCommand((MenuShortcutAction.ACCEPT,), "to confirm"),
        MenuFooterCommand((MenuShortcutAction.CANCEL,), "to go back"),
    ),
)

CLOSE_MENU_FOOTER_HINT: typing.Final[MenuFooterHint] = MenuFooterHint(
    commands=(
        MenuFooterCommand(
            (
                MenuShortcutAction.ACCEPT,
                MenuShortcutAction.CANCEL,
            ),
            "to close",
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class MenuOption(object):
    """描述菜单选项。子菜单工厂只构造请求，由控制器同步入栈，普通操作使用 on_select。

    dismiss_on_select 决定本项直接选中或子菜单提交时是否完成当前菜单。
    子菜单取消只恢复本层，不提交选项值。
    """
    value: typing.Any
    label: str
    detail: str = ""
    on_select: typing.Callable[[], None] | None = None
    dismiss_on_select: bool = True
    child_menu: typing.Callable[[], "MenuRequest"] | None = None
    disabled: bool = False
    disabled_reason: str = ""
    selected_detail: str = ""
    is_current: bool = False
    is_default: bool = False
    search_value: str | None = None
    disabled_gutter_marker: str = ""
    selected_body: tuple[str, ...] = ()
    selected_footer_hint: MenuFooterValue = ""
    columns: tuple[str, ...] = ()
    column_styles: tuple[str, ...] = ()
    row_style: str = ""
    selected_row_style: str = ""
    selected_body_fragments: tuple[FormattedLine, ...] = ()
    selected_body_line_limits: tuple[int | None, ...] = ()
    category: str = ""
    category_style: str = ""
    edit_on_select: bool = False
    compact_label: str = ""


@dataclass(frozen=True, slots=True)
class MenuTab(object):
    """描述选择菜单中的一个分类页签。"""
    tab_id: str
    label: str
    options: tuple[MenuOption, ...] = ()
    footer_hint: MenuFooterValue | None = None


@dataclass(frozen=True, slots=True)
class MenuAction(object):
    """描述一次需要在下一次事件循环执行的菜单业务操作。"""
    callback: typing.Callable[[], None]
    name: str = "tui menu action"
    session_id: int | None = None


@dataclass(frozen=True, slots=True)
class MenuPage:
    """逐题视图的同步回调。编辑和选项变化由问题持有者处理，未提交的文字只存入该题草稿。

    预览备注时焦点仍在选项。close_editor 的参数指定是否保留确认状态，末页不设 advance。
    """

    compact_footer_hint: str
    edit: typing.Callable[[int], "MenuRequest"] | None = None
    close_editor: typing.Callable[[bool], "MenuRequest"] | None = None
    move: typing.Callable[[int], "MenuRequest"] | None = None
    advance: typing.Callable[[str], "MenuRequest"] | None = None
    answered: bool = False
    confirmation: bool = False
    selection_cleared: bool = False
    preview_notes: bool = False
    revise: typing.Callable[[int | None, bool], "MenuRequest"] | None = None
    draft: typing.Callable[[str, bool], "MenuRequest | None"] | None = None
    measure_pages: typing.Callable[[], typing.Iterator["MenuRequest"]] | None = None
    input_clipped: bool = False
    interacted: bool = False
    countdown: str = ""


@dataclass(frozen=True, slots=True)
class MenuRequest(object):
    """描述运行期内嵌菜单。on_open 只在入栈时调用一次。

    回调可启动异步工作，在同一事件循环用收到的刷新函数更新本页。
    页面关闭后刷新失效，不能借此打开新页面或提交选择。
    """
    title: str | FormattedLine
    options: tuple[MenuOption, ...] = ()
    body: tuple[str, ...] = ()
    selected: int = 0
    status: str = ""
    help_text: str = ""
    view_id: str | None = None
    generation: int = 0
    on_open: typing.Callable[[MenuRefresh], None] | None = None
    searchable: bool = False
    text_input_mode: MenuTextInputMode = MenuTextInputMode.NONE
    text_input_max_rows: int = 1
    text_input_max_length: int | None = None
    text_input_allow_empty: bool = False
    text_input_preserve_whitespace: bool = False
    text_input_result_factory: typing.Callable[[str], Hashable] | None = None
    page: MenuPage | None = None
    initial_query: str = ""
    text_input_gutter: str = ""
    text_input_gutter_style: str = ""
    search_placeholder: str = "Search"
    search_matcher: typing.Callable[[str, MenuOption], bool] | None = None
    search_ranker: typing.Callable[
                       [str, MenuOption],
                       tuple[int, str] | None,
                   ] | None = None
    search_prompt_prefix: str = "  Search: "
    search_prompt_style: str = ""
    search_help_text: str = ""
    search_query_style: str = ""
    search_empty_text: str = ""
    empty_accept_action: MenuEmptyAcceptAction = MenuEmptyAcceptAction.CANCEL
    footer_note: str = ""
    footer_hint: MenuFooterValue = ""
    footer_tone: MenuFooterTone = MenuFooterTone.DEFAULT
    footer_right: str = ""
    footer_right_active: str = ""
    allow_cancel: bool = True
    cancel_value: Hashable | None = None
    interrupt_on_eof: bool = False
    description_layout: MenuDescriptionLayout = MenuDescriptionLayout.COLUMNS
    description_separator: str = "  "
    min_description_width: int = 24
    tabs: tuple[MenuTab, ...] = ()
    active_tab_id: str | None = None
    tabs_in_header: bool = True
    surface_style: str = "class:menu-card"
    column_width_mode: MenuColumnWidthMode = MenuColumnWidthMode.AUTO_ALL_ROWS
    row_display: MenuRowDisplay = MenuRowDisplay.WRAPPED
    name_column_width: int | None = None
    title_accent_suffix: str = ""
    body_warning: str = ""
    compact_title: str = ""
    compact_body: str = ""
    on_space: typing.Callable[[], None] | None = None
    on_t: typing.Callable[[], None] | None = None
    on_ctrl_c: typing.Callable[[], bool] | None = None
    table_column_widths: tuple[int, ...] = ()
    show_option_gutter: bool = True
    show_all_options: bool = False
    body_as_table_header: bool = False
    separate_options: bool = True
    body_preserve_spacing: bool = False
    body_styles: tuple[str, ...] = ()
    body_fragments: tuple[FormattedLine, ...] = ()
    body_wrap: bool = False
    body_line_limits: tuple[int | None, ...] = ()
    status_style: str = ""
    selection_marker: str = "›"
    surface_horizontal_inset: int | None = None


if __name__ == '__main__':
    pass
