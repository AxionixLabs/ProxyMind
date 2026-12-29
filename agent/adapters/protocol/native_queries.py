# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import typing

if typing.TYPE_CHECKING:
    from agent_runtime import AsyncAgentRuntimeClient
    from agent_runtime.generated.v2_all import ThreadGoal


class _CursorPage(typing.Protocol):
    """单次内核查询的已校验响应，游标只用于同一查询的下一页。"""

    next_cursor: str | None


_Page = typing.TypeVar("_Page", bound=_CursorPage)


async def query_pages(
    fetch: typing.Callable[[str | None], typing.Awaitable[_Page]], *, repeated: Exception,
) -> typing.AsyncIterator[_Page]:
    """按需读取，交付前拒绝循环游标，调用方保留各自的请求和错误边界。"""
    cursor = None
    seen: set[str] = set()
    while True:
        page = await fetch(cursor)
        cursor = page.next_cursor
        if cursor and cursor in seen:
            raise repeated
        yield page
        if not cursor:
            return
        seen.add(cursor)


async def read_goal(client: AsyncAgentRuntimeClient, tid: str) -> ThreadGoal | None:
    """只读线程目标，由菜单、启动预检和回执对账分别判定目标状态。"""
    from agent_runtime.generated.v2_all import ThreadGoalGetResponse

    result = await client.request("thread/goal/get", {"threadId": tid}, response_model=ThreadGoalGetResponse)
    return result.goal


if __name__ == '__main__':
    pass
