# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import dataclass


__all__ = (
    "EXEC_COMMAND_DEFAULT_TIMEOUT_SEC",
    "KernelTerminal",
    "KernelTerminalPort",
    "WorkspaceProcessPort",
    "ProcessSessionSnapshot",
)


EXEC_COMMAND_DEFAULT_TIMEOUT_SEC = 1800


@dataclass(frozen=True, slots=True)
class KernelTerminal:
    """内核线程持有的后台终端快照，进程标识不能用于宿主进程管理器。"""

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


@dataclass(frozen=True, slots=True)
class ProcessSessionSnapshot:
    """由进程管理器持有的只读展示事实；观察者不得消费模型输出或改变进程生命周期。"""

    session_id: str
    cid: str
    sid: str
    turn_id: str
    call_id: str
    command: str
    cwd: str
    revision: int
    output_lines: tuple[str, ...]
    dropped_lines: int
    exit_code: int | None
    completed: bool
    elapsed_ms: int


class WorkspaceProcessPort(typing.Protocol):
    """管理宿主用户进程的状态和生命周期，模型命令由内核负责。"""

    async def running_exec_sessions(self) -> dict[str, typing.Any]:
        """返回工作区全部持续命令会话的权威快照。"""
        ...

    async def exec_session_snapshots(self) -> tuple[ProcessSessionSnapshot, ...]:
        """读取原始工具调用的开始、输出和完成事实，不消费工具轮询缓冲。"""
        ...

    async def stop_exec_sessions(
        self,
        *,
        session_ids: typing.Iterable[str] | None = None,
    ) -> dict[str, typing.Any]:
        """停止指定或全部持续命令会话并返回逐项结果。"""
        ...

    async def wait_exec_sessions_update(
        self,
        *,
        revision: int,
        timeout_sec: float,
    ) -> dict[str, typing.Any]:
        """等待工作区进程集合发生变化。"""
        ...

    async def exec_session_output_snapshot(
        self,
        *,
        session_id: str,
        max_output_chars: int = 12000,
    ) -> dict[str, typing.Any]:
        """返回持续命令会话的只读输出快照。"""
        ...

    async def control_exec_session(
        self,
        *,
        session_id: str,
        control: str,
    ) -> dict[str, typing.Any]:
        """对持续命令会话执行显式控制。"""
        ...


if __name__ == '__main__':
    pass
