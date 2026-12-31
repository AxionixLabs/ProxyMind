# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import typing

from agent.adapters.protocol.native_queries import (
    query_pages,
    read_goal,
)
from agent.protocol.items import select_reply

if typing.TYPE_CHECKING:
    from agent_runtime import (
        AsyncAgentRuntimeClient,
        ReceiptStore,
    )
    from agent_runtime.generated.v2_all import (
        ThreadItemEntry,
        Turn,
    )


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

    async for page in query_pages(
        lambda cursor: client.request("thread/turns/list", {
            "threadId": tid, "limit": limit, "cursor": cursor,
            "sortDirection": "desc", "itemsView": "full" if full else "notLoaded",
        }, response_model=ThreadTurnsListResponse),
        repeated=ValueError("内核返回重复历史游标"),
    ):
        if len({turn.id for turn in page.data}) != len(page.data):
            raise ValueError("内核返回重复轮次")
        for turn in page.data:
            yield turn


async def _items(
    client: AsyncAgentRuntimeClient, tid: str, turn_id: str | None,
) -> typing.AsyncIterator[ThreadItemEntry]:
    """按时间顺序读取同一线程的条目，限定轮次时逐条核对归属。"""
    from agent_runtime.generated.v2_all import ThreadItemsListResponse

    async for page in query_pages(
        lambda cursor: client.request("thread/items/list", {
            "threadId": tid, **({"turnId": turn_id} if turn_id is not None else {}), "cursor": cursor,
            "sortDirection": "asc", "limit": 64,
        }, response_model=ThreadItemsListResponse),
        repeated=ValueError("内核返回重复条目游标"),
    ):
        for entry in page.data:
            if turn_id is not None and entry.turn_id != turn_id:
                raise ValueError("内核返回了不同轮次的条目")
            yield entry


async def load_turn_items(client: AsyncAgentRuntimeClient, tid: str, turn: Turn) -> Turn:
    """按轮次读取已验证归属的完整条目。"""
    from agent_runtime.generated.v2_all import TurnItemsView

    items = [entry.item async for entry in _items(client, tid, turn.id)]
    return turn.model_copy(update={"items": items, "items_view": TurnItemsView.full})


async def _unique_input_turn(client: AsyncAgentRuntimeClient, tid: str, message_id: str) -> str | None:
    """内核允许重复消息标识，读完所有页后仅采纳唯一归属。"""
    from agent_runtime.generated.v2_all import UserMessageThreadItem

    found = None
    async for entry in _items(client, tid, None):
        item = entry.item.root
        if isinstance(item, UserMessageThreadItem) and item.client_id == message_id:
            if found is not None or not entry.turn_id.strip():
                return None
            found = entry.turn_id
    return found


async def recorded_turn(
    client: AsyncAgentRuntimeClient, receipts: ReceiptStore, tid: str, key: str,
    *, client_message_id: str | None = None, include_active: bool = False,
) -> Turn | None:
    """按回执定位单轮，持续目标还需核对目标终态，禁止把中间轮次当成成功。"""
    from agent_runtime.generated.v2_all import (
        TurnStatus,
        UserMessageThreadItem,
    )

    receipt = receipts.turn(tid, key)
    if receipt is None:
        return None
    turn_id = receipt.turn_id
    state = receipt.state
    if turn_id is None:
        if state != "unknown" or not client_message_id or client_message_id != key:
            return None
        turn_id = await _unique_input_turn(client, tid, client_message_id)
        state = "accepted"
    if not turn_id:
        return None
    if state == "active":
        goal = await read_goal(client, tid)
        if goal is not None and (goal.thread_id != tid or goal.status.value == "active"):
            return None
        state = goal.status.value if goal else "cleared"
    async for turn in recent_turns(client, tid):
        if turn.id != turn_id:
            if receipt.state == "active":
                return None
            continue
        if turn.status == TurnStatus.in_progress:
            return turn if include_active and receipt.turn_id == turn.id and receipts.turn(tid, key) == receipt else None
        result = await load_turn_items(client, tid, turn)
        if receipt.turn_id is None and sum(
            isinstance(item.root, UserMessageThreadItem) and item.root.client_id == client_message_id
            for item in result.items
        ) != 1:
            return None
        if receipts.turn(tid, key) != receipt:
            return None
        if state not in {"accepted", "complete"} and result.status == TurnStatus.completed:
            return result.model_copy(update={"status": TurnStatus.interrupted})
        return result
    return None


if __name__ == '__main__':
    pass
