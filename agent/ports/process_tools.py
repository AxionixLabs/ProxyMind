# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import dataclass


__all__ = (
    "KernelTerminal",
    "KernelTerminalPort",
)


@dataclass(frozen=True, slots=True)
class KernelTerminal:
    """内核线程持有的后台终端快照，进程标识仅在该线程内有效。"""

    item_id: str
    process_id: str
    command: str
    cwd: str
    os_pid: int | None = None
    cpu_percent: float | None = None
    rss_kb: int | None = None


class KernelTerminalPort(typing.Protocol):
    """当前会话后台终端的查询和停止入口，实现方只能借用会话已有连接。"""

    async def running(self) -> tuple[KernelTerminal, ...]:
        """返回当前内核线程的后台终端，不含宿主进程。"""
        ...

    async def stop_all(self) -> tuple[str, ...]:
        """终止本次查询确认的内核终端，返回未确认终止的进程标识。"""
        ...


if __name__ == '__main__':
    pass
