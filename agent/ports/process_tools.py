# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Mapping
from dataclasses import dataclass

from agent.domain.execution_policy import SandboxPermission
from agent.domain.permission_profiles import PermissionProfile
from agent.ports.capabilities import SandboxMode

__all__ = (
    "SHELL_COMMAND_DEFAULT_TIMEOUT_SEC",
    "EXEC_COMMAND_DEFAULT_COLUMNS",
    "EXEC_COMMAND_DEFAULT_IDLE_TIMEOUT_SEC",
    "EXEC_COMMAND_DEFAULT_OUTPUT_CHARS",
    "EXEC_COMMAND_DEFAULT_ROWS",
    "EXEC_COMMAND_DEFAULT_TIMEOUT_SEC",
    "EXEC_COMMAND_DEFAULT_YIELD_MS",
    "EXEC_COMMAND_MAX_YIELD_MS",
    "EXEC_COMMAND_MIN_YIELD_MS",
    "EXEC_COMMAND_WINDOWS_MIN_YIELD_MS",
    "WRITE_STDIN_DEFAULT_OUTPUT_CHARS",
    "WRITE_STDIN_DEFAULT_WAIT_MS",
    "WRITE_STDIN_EMPTY_MAX_WAIT_MS",
    "WRITE_STDIN_EMPTY_MIN_WAIT_MS",
    "WRITE_STDIN_MAX_WAIT_MS",
    "WRITE_STDIN_MIN_WAIT_MS",
    "UserShellPort",
    "KernelTerminal",
    "KernelTerminalPort",
    "WorkspaceProcessPort",
    "ProcessSessionSnapshot",
)


SHELL_COMMAND_DEFAULT_TIMEOUT_SEC = 60
EXEC_COMMAND_DEFAULT_COLUMNS = 80
EXEC_COMMAND_DEFAULT_IDLE_TIMEOUT_SEC = 300
EXEC_COMMAND_DEFAULT_OUTPUT_CHARS = 24_000
EXEC_COMMAND_DEFAULT_ROWS = 24
EXEC_COMMAND_DEFAULT_TIMEOUT_SEC = 1800
EXEC_COMMAND_DEFAULT_YIELD_MS = 10_000
EXEC_COMMAND_MIN_YIELD_MS = 250
EXEC_COMMAND_WINDOWS_MIN_YIELD_MS = 10_000
EXEC_COMMAND_MAX_YIELD_MS = 30_000
WRITE_STDIN_DEFAULT_OUTPUT_CHARS = 12_000
WRITE_STDIN_DEFAULT_WAIT_MS = 250
WRITE_STDIN_MIN_WAIT_MS = 250
WRITE_STDIN_MAX_WAIT_MS = 30_000
WRITE_STDIN_EMPTY_MIN_WAIT_MS = 5_000
WRITE_STDIN_EMPTY_MAX_WAIT_MS = 300_000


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
    """定义绑定工作区的本地命令执行与持续会话操作。"""

    agent_id: str

    async def shell_command(
        self,
        *,
        command: str,
        cwd: str = ".",
        timeout_sec: int = SHELL_COMMAND_DEFAULT_TIMEOUT_SEC,
        output_encoding: str = "auto",
        sandbox_mode: SandboxMode = "danger-full-access",
        sandbox_permissions: SandboxPermission = "use_default",
        additional_permissions: PermissionProfile | None = None,
        cid: str = "",
        sid: str = "",
        run_id: str = "",
        environment_id: str = "",
    ) -> Mapping[str, typing.Any]:
        """执行单条命令并返回由调用方校验的结果信封。"""
        ...

    async def exec_command(
        self,
        *,
        command: str,
        cwd: str = ".",
        shell: str | None = None,
        tty: bool = False,
        terminal_rows: int = EXEC_COMMAND_DEFAULT_ROWS,
        terminal_columns: int = EXEC_COMMAND_DEFAULT_COLUMNS,
        yield_time_ms: int = EXEC_COMMAND_DEFAULT_YIELD_MS,
        max_output_chars: int = EXEC_COMMAND_DEFAULT_OUTPUT_CHARS,
        timeout_sec: int = EXEC_COMMAND_DEFAULT_TIMEOUT_SEC,
        idle_timeout_sec: int = EXEC_COMMAND_DEFAULT_IDLE_TIMEOUT_SEC,
        cid: str = "",
        sid: str = "",
        run_id: str = "",
        turn_id: str = "",
        call_id: str = "",
        environment_id: str = "",
        sandbox_mode: SandboxMode = "danger-full-access",
        sandbox_permissions: SandboxPermission = "use_default",
        additional_permissions: PermissionProfile | None = None,
    ) -> Mapping[str, typing.Any]:
        """启动持续命令会话并返回首批输出。"""
        ...

    async def write_stdin(
        self,
        *,
        session_id: str,
        stdin: str = "",
        wait_ms: int = WRITE_STDIN_DEFAULT_WAIT_MS,
        max_output_chars: int = WRITE_STDIN_DEFAULT_OUTPUT_CHARS,
        control: str = "none",
        terminal_rows: int | None = None,
        terminal_columns: int | None = None,
        cid: str = "",
        sid: str = "",
        call_id: str = "",
    ) -> Mapping[str, typing.Any]:
        """写入、轮询或控制持续命令会话。"""
        ...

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


class UserShellPort(typing.Protocol):
    """定义用户显式 Shell 会话的启动、观察和控制边界。"""

    async def start_user_shell_session(
        self,
        *,
        command: str,
        args: typing.Sequence[str],
        timeout_sec: int = 3600,
        idle_timeout_sec: int = 1800,
        owner_cid: str = "",
        owner_sid: str = "",
    ) -> dict[str, typing.Any]:
        """启动一项绑定当前工作区的用户 Shell 会话。"""
        ...

    async def running_exec_sessions(self) -> dict[str, typing.Any]:
        """返回用户 Shell 会话快照。"""
        ...

    async def wait_exec_session_update(
        self,
        session_id: str,
        *,
        revision: int,
        timeout_sec: float,
    ) -> dict[str, typing.Any]:
        """等待指定用户 Shell 会话的输出或终态变化。"""
        ...

    async def exec_session_output_snapshot(
        self,
        *,
        session_id: str,
        max_output_chars: int = 12000,
    ) -> dict[str, typing.Any]:
        """返回用户 Shell 会话的只读输出快照。"""
        ...

    async def control_exec_session(
        self,
        *,
        session_id: str,
        control: str,
    ) -> dict[str, typing.Any]:
        """中断或终止指定用户 Shell 会话。"""
        ...

    async def mark_exec_session_background(self, session_id: str) -> bool:
        """把指定用户 Shell 会话转入后台观察。"""
        ...


if __name__ == '__main__':
    pass
