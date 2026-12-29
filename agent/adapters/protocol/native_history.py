# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import typing

from agent.protocol.items import select_reply

if typing.TYPE_CHECKING:
    from agent_runtime import AsyncAgentRuntimeClient
    from agent_runtime.generated.v2_all import Turn


def final_reply_item(turn: Turn) -> tuple[str, str] | None:
    """从已核实的内核轮次恢复审查摘要或最终答复。"""
    from agent_runtime.generated.v2_all import (
        AgentMessageThreadItem,
        ExitedReviewModeThreadItem,
    )

    for item in reversed(turn.items):
        if isinstance(item.root, ExitedReviewModeThreadItem) and item.root.review:
            return item.root.id, item.root.review
    messages = [item.root for item in turn.items if isinstance(item.root, AgentMessageThreadItem)]
    key = select_reply((message.id, message.phase.value if message.phase else None) for message in messages)
    return next(((message.id, message.text) for message in messages if message.id == key), None)


async def recent_turns(
    client: AsyncAgentRuntimeClient, tid: str, *, limit: int = 16, full: bool = False,
) -> typing.AsyncIterator[Turn]:
    """从最新轮次向前翻页，调用方找到目标后即可停止。"""
    from agent_runtime.generated.v2_all import ThreadTurnsListResponse

    cursor = None
    cursors: set[str] = set()
    while True:
        page = await client.request("thread/turns/list", {
            "threadId": tid, "limit": limit, "cursor": cursor,
            "sortDirection": "desc", "itemsView": "full" if full else "notLoaded",
        }, response_model=ThreadTurnsListResponse)
        if len({turn.id for turn in page.data}) != len(page.data):
            raise ValueError("内核返回重复轮次")
        for turn in page.data:
            yield turn
        cursor = page.next_cursor
        if not cursor:
            return
        if cursor in cursors:
            raise ValueError("内核返回重复历史游标")
        cursors.add(cursor)


async def load_turn_items(client: AsyncAgentRuntimeClient, tid: str, turn: Turn) -> Turn:
    """只加载指定线程和轮次的有序条目，拒绝跨轮次结果和重复游标。"""
    from agent_runtime.generated.v2_all import ThreadItemsListResponse

    items = []
    cursors: set[str] = set()
    cursor = None
    while True:
        page = await client.request("thread/items/list", {
            "threadId": tid, "turnId": turn.id, "cursor": cursor,
            "sortDirection": "asc", "limit": 64,
        }, response_model=ThreadItemsListResponse)
        for entry in page.data:
            if entry.turn_id != turn.id:
                raise ValueError("内核返回了不同轮次的条目")
            items.append(entry.item)
        cursor = page.next_cursor
        if not cursor:
            return turn.model_copy(update={"items": items})
        if cursor in cursors:
            raise ValueError("内核返回重复条目游标")
        cursors.add(cursor)


if __name__ == '__main__':
    pass
