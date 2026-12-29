# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
)

from agent.adapters.protocol.native_sessions import (
    NativeConnection,
    NativeSessions,
)
from agent.ports.conversation import RootConversationPort
from agent.ports.process_tools import KernelTerminal


class _Terminal(BaseModel):
    """校验内核终端清单，系统进程号仅供显示。"""

    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    item_id: str = Field(alias="itemId", min_length=1)
    process_id: str = Field(alias="processId", min_length=1)
    command: str
    cwd: str
    os_pid: int | None = Field(alias="osPid", default=None, ge=1)
    cpu_percent: float | None = Field(alias="cpuPercent", default=None, ge=0)
    rss_kb: int | None = Field(alias="rssKb", default=None, ge=0)


class _Page(BaseModel):
    """单页后台终端及内核提供的下一页游标。"""

    model_config = ConfigDict(strict=True)
    data: list[_Terminal]
    next_cursor: str | None = Field(alias="nextCursor", default=None)


class _Termination(BaseModel):
    """仅接受内核显式报告的终止结果。"""

    model_config = ConfigDict(strict=True)
    terminated: bool


@dataclass(frozen=True, slots=True)
class NativeTerminals:
    """只在当前会话已有的连接上操作内核终端，轮次空闲时也可使用。"""

    sessions: NativeSessions
    conversation: RootConversationPort

    def _connection(self) -> NativeConnection | None:
        """绑定本地会话和内核连接，不为查询启动新进程。"""
        cid, sid = self.conversation.cid, self.conversation.sid
        return self.sessions.connections.get((cid, sid)) if cid and sid else None

    def _check(self, connection: NativeConnection, tid: str) -> None:
        """分页及停止前后重新核对连接和线程，避免跨会话误操作。"""
        if self._connection() is not connection or connection.tid != tid:
            raise RuntimeError("Kernel terminal session changed")

    async def _list(self, connection: NativeConnection, tid: str) -> tuple[KernelTerminal, ...]:
        """按线程读取完整清单，拒绝重复进程和循环游标。"""
        from agent_runtime import AgentRuntimeError

        rows: dict[str, KernelTerminal] = {}
        seen: set[str] = set()
        params = {"threadId": tid}
        try:
            async with asyncio.timeout(5):
                while True:
                    self._check(connection, tid)
                    page = await connection.client.request(
                        "thread/backgroundTerminals/list", params, response_model=_Page,
                    )
                    self._check(connection, tid)
                    for row in page.data:
                        if row.process_id in rows or not row.process_id.strip() or not row.item_id.strip():
                            raise RuntimeError("Invalid kernel terminal identity")
                        rows[row.process_id] = KernelTerminal(
                            item_id=row.item_id, process_id=row.process_id, command=row.command, cwd=row.cwd,
                            os_pid=row.os_pid, cpu_percent=row.cpu_percent, rss_kb=row.rss_kb,
                        )
                    if not page.next_cursor:
                        return tuple(rows.values())
                    if page.next_cursor in seen:
                        raise RuntimeError("Invalid kernel terminal cursor")
                    seen.add(page.next_cursor)
                    params = {"threadId": tid, "cursor": page.next_cursor}
        except (AgentRuntimeError, OSError, TimeoutError, ValidationError) as error:
            raise RuntimeError("Unable to read kernel background terminals") from error

    async def running(self) -> tuple[KernelTerminal, ...]:
        """列出当前内核连接上的后台终端。"""
        connection = self._connection()
        if connection is None or not connection.tid:
            return ()
        return await self._list(connection, connection.tid)

    async def stop_all(self) -> tuple[str, ...]:
        """重新核对操作与进程身份，仅向原连接发送终止请求，不重试未知结果。"""
        connection = self._connection()
        if connection is None or not connection.tid:
            return ()
        from agent_runtime import AgentRuntimeError

        tid = connection.tid
        initial = await self._list(connection, tid)
        if not initial:
            return ()
        current = {item.process_id: item for item in await self._list(connection, tid)}
        failures = []
        for terminal in initial:
            pid = terminal.process_id
            match = current.get(pid)
            if match is None:
                continue
            if match.item_id != terminal.item_id:
                failures.append(pid)
                continue
            self._check(connection, tid)
            try:
                async with asyncio.timeout(5):
                    result = await connection.client.request(
                        "thread/backgroundTerminals/terminate",
                        {"threadId": tid, "processId": pid}, response_model=_Termination,
                    )
                if not result.terminated:
                    failures.append(pid)
            except (AgentRuntimeError, OSError, TimeoutError, ValidationError):
                failures.append(pid)
            self._check(connection, tid)
        return tuple(failures)


if __name__ == '__main__':
    pass
