# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from .geometry import (
    ActiveViewLayout,
    AuxiliaryPaneLayout,
    ComposerLayout,
    OverlayLayout,
)


def measure_composer_layout(
    *,
    available_height: int,
    input_content_height: int,
    popup_visible: bool,
    completion_hint_height: int,
    completion_candidate_count: int,
    input_surface_padding_height: int,
    completion_max_height: int,
) -> ComposerLayout:
    """在给定底部预算内计算输入区、补全和 footer 高度。"""
    available = max(0, int(available_height))
    if available == 0:
        return ComposerLayout(0, 0, 0, 0, 0)
    # 输入至少占一行，装饰留白不能导致整个输入表面失去布局。
    padding = min(
        max(0, int(input_surface_padding_height)),
        (available - 1) // 2,
    )
    minimum_surface_height = padding * 2 + 1
    hint_height = max(0, int(completion_hint_height))

    footer_height = int(
        not popup_visible
        and available >= minimum_surface_height + 1
    )
    input_available_height = max(
        1,
        available - padding * 2 - footer_height,
    )
    input_height = min(
        max(1, int(input_content_height)),
        input_available_height,
    )
    popup_available_height = max(
        0,
        available - padding * 2 - input_height,
    )
    popup_height = (
        min(
            max(0, int(completion_max_height)) + hint_height,
            max(0, int(completion_candidate_count)) + hint_height,
            popup_available_height,
        )
        if popup_visible
        else 0
    )

    return ComposerLayout(
        input_top_padding_height=padding,
        input_height=input_height,
        input_bottom_padding_height=padding,
        popup_height=popup_height,
        footer_height=footer_height,
    )


def allocate_auxiliary_pane_layout(
    *,
    available_height: int,
    composer_height: int,
    natural_status_height: int,
    natural_process_status_height: int,
    natural_queued_height: int,
) -> AuxiliaryPaneLayout:
    """按剩余高度分配状态、进程、排队消息和交互间距。"""
    remaining_height = max(
        0,
        int(available_height) - max(0, int(composer_height)),
    )
    natural_status = max(0, int(natural_status_height))
    natural_process = max(0, int(natural_process_status_height))
    natural_queued = max(0, int(natural_queued_height))

    # 先为每个存在的表面保留一个入口，再分配详情。
    natural_heights = (natural_status, natural_process, natural_queued)
    heights = [0, 0, 0]
    for index, natural in enumerate(natural_heights):
        if remaining_height and natural:
            heights[index] = 1
            remaining_height -= 1
    for index, natural in enumerate(natural_heights):
        extra = min(natural - heights[index], remaining_height)
        heights[index] += extra
        remaining_height -= extra
    status_height, process_status_height, queued_height = heights
    interaction_gap_height = int(
        natural_queued == 0
        and bool(natural_status or natural_process)
        and remaining_height > 0
    )
    return AuxiliaryPaneLayout(
        status_height=status_height,
        process_status_height=process_status_height,
        queued_height=queued_height,
        interaction_gap_height=interaction_gap_height,
    )


def allocate_approval_view_layout(
    *,
    available_height: int,
    natural_content_height: int,
    natural_footer_height: int,
) -> ActiveViewLayout:
    """在底部预算内分配审批内容和 footer 高度。"""
    available = max(0, int(available_height))
    natural_content = max(0, int(natural_content_height))
    minimum_content = min(available, natural_content, 1)
    footer_height = min(
        available - minimum_content, max(0, int(natural_footer_height)),
    )
    content_height = min(natural_content, available - footer_height)
    return ActiveViewLayout(
        surface="approval",
        available_height=available,
        top_padding_height=0,
        content_height=content_height,
        bottom_padding_height=0,
        footer_height=footer_height,
    )


def allocate_menu_view_layout(
    *,
    available_height: int,
    natural_content_height: int,
    natural_footer_height: int,
    vertical_inset: int,
) -> ActiveViewLayout:
    """在底部预算内分配菜单内容、留白和 footer 高度。"""
    available = max(0, int(available_height))
    natural_content = max(0, int(natural_content_height))
    # 短窗口优先给标题、警告和确认选项让位，再分配装饰留白。
    minimum_content = min(available, natural_content, 4)
    footer_height = min(
        available - minimum_content, max(0, int(natural_footer_height)),
    )
    inset = min(
        max(0, int(vertical_inset)),
        (available - footer_height - minimum_content) // 2,
    )
    content_height = min(natural_content, available - inset * 2 - footer_height)
    return ActiveViewLayout(
        surface="menu",
        available_height=available,
        top_padding_height=inset,
        content_height=content_height,
        bottom_padding_height=inset,
        footer_height=footer_height,
    )


def measure_overlay_layout(
    *,
    total_height: int,
    footer_max_height: int,
) -> OverlayLayout:
    """计算单行标题 overlay 的正文和 footer 高度。"""
    height = max(0, int(total_height))
    # 阅读表面至少保留一行正文；极短窗口先收缩装饰。
    minimum_content = min(1, height)
    header_height = min(1, height - minimum_content)
    footer_height = min(
        max(0, int(footer_max_height)),
        height - header_height - minimum_content,
    )
    return OverlayLayout(
        header_height=header_height,
        content_height=max(0, height - header_height - footer_height),
        footer_height=footer_height,
    )


if __name__ == '__main__':
    pass
