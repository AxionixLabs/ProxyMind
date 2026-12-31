# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from enum import Enum

from prompt_toolkit.utils import get_cwidth

from agent.application.views.context_usage import (
    ContextUsageView,
    context_remaining_percent,
)
from frontends.terminal.text import sanitize_terminal_text
from frontends.terminal.text_layout import clip_display_text
from frontends.tui.contracts.text import FormattedText
from metadata import const
from ..fragments import clip_fragments


FOOTER_RIGHT_MARGIN = 2
FOOTER_CONTEXT_GAP = 1
CONTEXT_PERCENT_WIDTH = len("100% context left")


class FooterMode(str, Enum):
    """描述输入 footer 当前采用的互斥展示模式。"""
    DEFAULT = "default"
    HISTORY_SEARCH = "history_search"
    HISTORY_BACKTRACK = "history_backtrack"
    QUEUE_SUBMISSION = "queue_submission"
    HIDDEN = "hidden"


def context_usage_label(view: ContextUsageView) -> str:
    """将可靠用量投影为默认 footer 文案，恢复中和未知状态不显示。"""
    if view.status == "initial":
        return "100% context left"
    if view.status != "known" or view.record is None:
        return ""
    percent = context_remaining_percent(view.record)
    if percent is not None:
        return f"{percent}% context left"
    total = view.record.total_token_usage
    if view.record.model_context_window is not None or total is None or not total.is_complete:
        return ""
    return f"{_compact_tokens(total.total_tokens)} used"


def _compact_tokens(value: int) -> str:
    """按 Codex 的三位有效数字规则缩写绝对 token 用量。"""
    for divisor, suffix in (
        (1_000_000_000_000, "T"),
        (1_000_000_000, "B"),
        (1_000_000, "M"),
        (1_000, "K"),
    ):
        if value >= divisor:
            decimals = 2 if value < 10 * divisor else 1 if value < 100 * divisor else 0
            scale = 10 ** decimals
            rounded, remainder = divmod(value * scale, divisor)
            if 2 * remainder > divisor or (2 * remainder == divisor and rounded % 2):
                rounded += 1
            formatted = str(rounded)
            if decimals:
                formatted = f"{rounded // scale}.{rounded % scale:0{decimals}d}"
                formatted = formatted.rstrip("0").rstrip(".")
            return formatted + suffix
    return str(value)


def _with_context(
    left: FormattedText, context: str, *, width: int, right_padding: int,
) -> FormattedText:
    """在单行右边距内放置用量，调用方先保证至少一列左右间隔。"""
    left_width = sum(get_cwidth(text) for _style, text in left)
    gap = width - right_padding - left_width - get_cwidth(context)
    return [*left, ("", " " * gap), ("class:footer.context", context), ("", " " * right_padding)]


def resolve_footer_mode(
    *,
    history_search_active: bool = False,
    history_backtrack_primed: bool,
    queue_submission_hint_visible: bool,
    submission_pending: bool,
) -> FooterMode:
    """按 footer 展示优先级返回唯一模式。"""
    if history_search_active:
        return FooterMode.HISTORY_SEARCH
    if history_backtrack_primed:
        return FooterMode.HISTORY_BACKTRACK
    if queue_submission_hint_visible:
        return FooterMode.QUEUE_SUBMISSION
    if submission_pending:
        return FooterMode.HIDDEN
    return FooterMode.DEFAULT


def _history_search_footer(
    *, width: int, query: str, status: str, accept: str, cancel: str,
) -> FormattedText:
    """先保留输入末端、光标和无匹配反馈，再按完整按键说明分配剩余空间。"""
    if width <= 0:
        return []
    query = sanitize_terminal_text(query).replace("\n", " ")
    suffix = "  no match" if status == "no_match" and width >= 14 else ""
    suffix_style = "class:footer.search-error" if suffix else "class:footer.search-status"
    query_width = get_cwidth(query)
    available = width - get_cwidth(suffix) - 1
    # 前缀只随窗口宽度变化，不能在输入或匹配状态切换时左右跳动。
    if width >= 46:
        label = "reverse-i-search: "
    elif width >= 26:
        label = "Search: "
    else:
        label = "/ " if width >= 6 else ""
    available -= get_cwidth(label)
    if status == "match":
        actions = [(key, action) for key, action in ((accept, "accept"), (cancel, "cancel")) if key]
        if actions:
            for hint in (
                "  " + " · ".join(f"{key} {action}" for key, action in actions),
                "  " + " · ".join(key for key, _ in actions),
            ):
                if query_width + get_cwidth(hint) <= available:
                    suffix = hint
                    break
    visible = clip_display_text(query, width=available, measure_width=get_cwidth, keep_end=True)
    fragments: FormattedText = [
        ("class:footer.search-label", label),
        ("class:footer.search-query", visible),
        ("class:footer.search-query", "█"),
    ]
    if suffix:
        fragments.append((suffix_style, suffix))
    return fragments


def footer_fragments(
    *,
    mode: FooterMode,
    width: int,
    model_label: str | None = "",
    remote: bool | None = None,
    permissions_label: str = "",
    raw_output_label: str = "",
    workspace_label: str = "",
    context_label: str = "",
    reserved_right_columns: int = 0,
    history_search_query: str = "",
    history_search_status: str = "idle",
    history_search_accept_label: str = "enter",
    history_search_cancel_label: str = "esc",
) -> FormattedText:
    """生成指定模式下的输入 footer 片段。"""
    context = sanitize_terminal_text(context_label).strip()
    right_padding = max(0, FOOTER_RIGHT_MARGIN - reserved_right_columns)
    context_width = max(CONTEXT_PERCENT_WIDTH, get_cwidth(context))
    if mode is FooterMode.HISTORY_SEARCH:
        return _history_search_footer(
            width=width, query=history_search_query, status=history_search_status,
            accept=history_search_accept_label, cancel=history_search_cancel_label,
        )
    if mode is FooterMode.HISTORY_BACKTRACK:
        return clip_fragments([
            ("class:footer.exit-key", "Esc"),
            ("class:footer.exit-hint", " again to edit previous message"),
        ], width=width)
    if mode is FooterMode.QUEUE_SUBMISSION:
        full_hint = "  tab to queue message"
        for candidate in (full_hint, "  tab to queue"):
            if get_cwidth(candidate) + context_width + FOOTER_CONTEXT_GAP + right_padding <= width:
                left = [("class:footer.queue-hint", candidate)]
                if context:
                    return _with_context(
                        left, context, width=width, right_padding=right_padding,
                    )
                return left
        hint = full_hint if get_cwidth(full_hint) <= width else "  tab to queue"
        return clip_fragments([("class:footer.queue-hint", hint)], width=width)
    if mode is FooterMode.HIDDEN:
        return []

    return _default_footer_fragments(
        width=width,
        environment_label=("" if remote is None else "Cloud" if remote else "Local"),
        model_label="" if remote else model_label or "-",
        permissions_label=permissions_label,
        raw_output_label=raw_output_label,
        workspace_label=workspace_label,
    )


def _footer_label(value: str) -> str:
    """把状态栏标签限制为一行，不改变其业务含义。"""
    return sanitize_terminal_text(value).replace("\n", " ").strip()


def _default_footer_fragments(
    *,
    width: int,
    environment_label: str,
    model_label: str,
    permissions_label: str,
    raw_output_label: str,
    workspace_label: str,
) -> FormattedText:
    """按重要性选择完整字段，再按固定阅读顺序输出。"""
    remaining = max(0, width)
    if not remaining:
        return []

    permissions = _footer_label(permissions_label)
    access_style = (
        "class:footer.access.full"
        if permissions.lower() == "full access"
        else "class:footer.access"
    )
    values = (
        ("class:footer.brand", const.APP_DESC),
        ("class:footer.brand", environment_label),
        ("class:footer.model", _footer_label(model_label)),
        (access_style, permissions),
        ("class:footer.raw", _footer_label(raw_output_label)),
        ("class:footer.workspace", _footer_label(workspace_label)),
    )
    # 先保留执行位置、权限和显示模式，视觉顺序不随宽度重新排列。
    priority = (1, 3, 4, 0, 2, 5)
    selected: dict[int, str] = {}
    separator = " · "
    separator_width = get_cwidth(separator)
    for index in priority:
        _, label = values[index]
        if not label:
            continue
        available = remaining - (separator_width if selected else 0)
        if available <= 0:
            continue
        if get_cwidth(label) > available:
            if index not in (2, 5) or available < 4:
                continue
            # 模型和工作区可以明确标注省略，权限不得被部分截断。
            label = clip_display_text(
                label, width=available, measure_width=get_cwidth, keep_end=index == 5,
            )
        selected[index] = label
        remaining = available - get_cwidth(label)

    if not selected:
        # 极窄窗口不输出空白；省略号明确表示当前标签不完整。
        for index in priority:
            style, label = values[index]
            if label:
                return [(style, clip_display_text(
                    label, width=remaining, measure_width=get_cwidth,
                ))]
        return []

    parts: FormattedText = []
    for index, (style, _) in enumerate(values):
        if index not in selected:
            continue
        if parts:
            parts.append(("class:footer.separator", separator))
        parts.append((style, selected[index]))
    return parts


def queued_row_budget(
    *,
    pending_active: bool,
    rejected_active: bool,
    queued_active: bool,
    max_height: int,
) -> tuple[int, int, int]:
    """返回三类待提交消息各自的最大行数。"""
    limit = max(0, int(max_height))
    active = (pending_active, rejected_active, queued_active)
    active_count = sum(active)
    if active_count <= 1:
        return (
            limit if pending_active else 0,
            limit if rejected_active else 0,
            limit if queued_active else 0,
        )

    rows = [0, 0, 0]
    base, remainder = divmod(limit, active_count)
    for index, item in enumerate(active):
        if not item:
            continue
        rows[index] = base
        if remainder:
            rows[index] += 1
            remainder -= 1
    return rows[0], rows[1], rows[2]


def join_queued_fragments(
    pending: FormattedText,
    rejected: FormattedText,
    queued: FormattedText,
    *,
    show_leading_gap: bool,
) -> FormattedText:
    """合并三类待提交消息并按需加入活动区间距。"""
    sections = tuple(
        section
        for section in (pending, rejected, queued)
        if section
    )
    fragments: FormattedText = []
    for index, section in enumerate(sections):
        if index:
            fragments.append(("", "\n"))
        fragments.extend(section)
    if fragments and show_leading_gap:
        return [("", "\n"), *fragments]
    return fragments


def input_prompt_fragments(*, shell_mode: bool) -> FormattedText:
    """生成输入区域首行的独立模式提示符。"""
    return [
        ("class:shell-escape", "!")
        if shell_mode
        else ("class:prompt.kicker", "›")
    ]


def placeholder_fragments(text: str) -> FormattedText:
    """生成输入区域中为光标保留首格的占位文本。"""
    return [("class:placeholder", f" {text}")]


def mention_header_fragments(
    *, query: str, modes: tuple[str, ...], active_mode: str,
    left_padding: int, width: int, height: int,
) -> FormattedText:
    """按可用行数展示引用标题、筛选项和查询，窄屏优先保留当前筛选。"""
    padding = " " * left_padding
    available = max(0, width - 2 * left_padding)
    result: FormattedText = []
    if height >= 3:
        result.append(("class:tui-menu.title", f"{padding}Mentions\n"))
    result.append(("", padding))
    visible = modes if get_cwidth(" ".join(f" {mode} " for mode in modes)) <= available else (active_mode,)
    for index, mode in enumerate(visible):
        if index:
            result.append(("", " "))
        style = "class:tui-menu.tab-selected reverse" if mode == active_mode else "class:tui-menu.tab"
        result.append((style, clip_display_text(f" {mode} ", width=available)))
    if height >= 2:
        label = clip_display_text(query or "Type to search mentions", width=available)
        result.append(("class:prompt.muted", f"\n{padding}{label}"))
    return result


def completion_hint_fragments(
    *, left_padding: int, width: int, mention: bool, selectable: bool, position: str,
) -> FormattedText:
    """仅展示可用的按键，单行候选在提示右侧保留位置反馈。"""
    keys = [("enter/tab" if mention else "enter", "insert"), ("esc", "close")]
    if mention and not selectable:
        keys = [("esc", "close"), ("←/→", "filter")]
    elif mention:
        keys.extend((("↑/↓", "select"), ("←/→", "filter")))
    # 引用菜单在窄屏保留一列右边距，避免位置数字落在终端不可绘制的末列。
    right = 1 if mention else left_padding
    if position:
        right += get_cwidth(position) + 1
    available = max(0, width - left_padding - right)
    while len(keys) > 2 and get_cwidth(" · ".join(f"{key} {label}" for key, label in keys)) > available:
        keys.pop(2)
    if selectable and get_cwidth(" · ".join(f"{key} {label}" for key, label in keys)) > available:
        keys[0] = ("enter", "insert")
    fragments: FormattedText = [("class:token-menu.hint", " " * left_padding)]
    used = 0
    for key, label in keys:
        separator = " · " if used else ""
        length = get_cwidth(f"{separator}{key} {label}")
        if used + length > available:
            break
        fragments.extend([
            ("class:token-menu.hint", separator),
            ("class:token-menu.hint.key", key),
            ("class:token-menu.hint", f" {label}"),
        ])
        used += length
    if position and width >= left_padding + right:
        fragments.append(("class:token-menu.hint", f"{' ' * (available - used + 1)}{position}"))
    return fragments


def completion_empty_fragments(
    *,
    left_padding: int,
    mention: bool = False,
    message: str = "no matches",
) -> FormattedText:
    """生成 completion 没有匹配项时的单行提示。"""
    return [(
        "class:completion-menu.empty.mention"
        if mention else "class:completion-menu.empty",
        f"{' ' * max(0, int(left_padding))}{message}",
    )]


def completion_candidate_fragments(
    *,
    display_text: str,
    display_meta_text: str,
    is_slash_command: bool,
    left_padding: int,
    column_min_width: int
) -> FormattedText:
    """生成精确匹配的单个 completion 候选行。"""
    padding_width = max(0, int(left_padding))
    display_width = get_cwidth(display_text)

    command_width = max(
        max(0, int(column_min_width)),
        display_width + padding_width + 1,
    )

    command_padding = " " * (
        command_width - display_width - padding_width
    )

    fragments: FormattedText = [(
        (
            "class:token-menu.command.current"
            if is_slash_command
            else "class:completion-menu.completion.current"
        ),
        f"{' ' * padding_width}{display_text}{command_padding}",
    )]

    if display_meta_text:
        fragments.append((
            (
                "class:token-menu.meta.command.current"
                if is_slash_command
                else "class:completion-menu.meta.completion.current"
            ),
            f" {display_meta_text} ",
        ))

    return fragments


if __name__ == '__main__':
    pass
