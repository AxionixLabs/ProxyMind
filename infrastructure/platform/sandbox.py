# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import os
import sys
import tempfile
import typing
import uuid
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agent.ports.interactive_process import TerminalSize

if typing.TYPE_CHECKING:
    from agent_runtime import AgentRuntimeClient
    from agent_runtime.models import (
        JsonObject,
        JsonValue,
    )


SandboxFailureStage = typing.Literal[
    "startup",
    "handshake",
    "request",
    "spawn",
    "control",
]


class SandboxError(RuntimeError):
    """保存 Sandbox 边界失败的稳定分类和后端诊断事实。"""

    def __init__(
        self,
        code: str,
        backend_code: str,
        detail: str,
        *,
        stage: SandboxFailureStage,
        retryable: bool,
    ) -> None:
        self.code = code
        self.backend_code = backend_code
        self.detail = detail
        self.stage = stage
        self.retryable = retryable
        message = backend_code
        if detail:
            message = f"{message}: {detail}"
        super().__init__(message)


class SandboxUnavailable(SandboxError):
    """表示当前平台的本地沙箱内核不可用。"""

    def __init__(
        self,
        detail: str,
        *,
        backend_code: str = "sandbox_unavailable",
        stage: SandboxFailureStage = "startup",
        retryable: bool = True,
    ) -> None:
        super().__init__(
            "sandbox_unavailable",
            backend_code,
            detail,
            stage=stage,
            retryable=retryable,
        )


class SandboxProtocolError(SandboxError):
    """表示内核返回了协议或执行错误。"""

    def __init__(
        self,
        backend_code: str,
        detail: str = "",
        *,
        stage: SandboxFailureStage | None = None,
        retryable: bool | None = None,
    ) -> None:
        code, default_stage, default_retryable = _protocol_failure_mapping(
            backend_code
        )
        super().__init__(
            code,
            backend_code,
            detail,
            stage=default_stage if stage is None else stage,
            retryable=(
                default_retryable if retryable is None else retryable
            ),
        )


class SandboxOutcomeUnknown(SandboxError):
    """表示命令连接失联后无法证明执行是否产生了副作用。"""

    def __init__(
        self,
        detail: str,
        *,
        backend_code: str = "kernel_disconnected",
        stage: SandboxFailureStage = "request",
    ) -> None:
        super().__init__(
            "execution_outcome_unknown",
            backend_code,
            detail,
            stage=stage,
            retryable=False,
        )


def _protocol_failure_mapping(
    backend_code: str,
) -> tuple[str, SandboxFailureStage, bool]:
    """把命令执行错误码映射为稳定的本地失败语义。"""
    if backend_code == "sandbox_spawn_failed":
        return "sandbox_process_start_failed", "spawn", False
    if backend_code in {
        "cwd_outside_workspace_roots",
        "sandbox_mode_disabled",
        "argv_empty",
    }:
        return "sandbox_request_invalid", "request", False
    return "sandbox_protocol_error", "request", False


def sandbox_backend_name(platform: str = sys.platform) -> str:
    """返回策略拒绝证据对应的执行平台。"""
    return {"win32": "windows", "darwin": "macos"}.get(platform, platform)


def _command_environment(source: Mapping[str, str]) -> dict[str, str]:
    """仅继承本地工具链、终端和网络代理所需的环境，不转发宿主凭据。"""
    allowed = {
        "HOME", "PATH", "USER", "LANG", "LC_ALL", "LC_CTYPE", "TMP", "TEMP", "TMPDIR", "SHELL",
        "TERM", "COLORTERM", "ZDOTDIR", "SYSTEMROOT", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "COMSPEC",
        "PATHEXT", "WINDIR", "PROGRAMDATA", "PROGRAMFILES", "PSMODULEPATH", "VIRTUAL_ENV",
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    }
    return {key: value for key, value in source.items() if key.upper() in allowed}


class SandboxProcess:
    """管理一条受限命令，按连接隔离输入、输出及终态。"""

    def __init__(self, client: "SandboxClient", process_id: str) -> None:
        """绑定宿主会话与内核进程标识。"""
        self.client = client
        self.pid = process_id
        self.returncode: int | None = None
        self.execution_outcome_unknown = False
        self.timed_out = False
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()
        self._exit = asyncio.Event()

    def finish(self, exit_code: int, *, outcome_unknown: bool = False) -> None:
        """输出排空后通知会话管理器，不把通信失败解释为执行成功。"""
        if self.returncode is None:
            self.returncode = exit_code
            self.execution_outcome_unknown = outcome_unknown
            self.stdout.feed_eof()
            self.stderr.feed_eof()
            self._exit.set()

    async def wait(self) -> int:
        """等待命令退出和输出流收束。"""
        await self._exit.wait()
        assert self.returncode is not None
        return self.returncode

    async def read_output(self, connection: AgentRuntimeClient, pool: ThreadPoolExecutor) -> None:
        """按 SDK 投递顺序消费当前命令的字节流，直至连接关闭。"""
        from agent_runtime.errors import TransportClosedError
        from agent_runtime.generated.v2_all import CommandExecOutputDeltaNotification

        try:
            while True:
                event = await asyncio.get_running_loop().run_in_executor(pool, connection.next_notification)
                if event.method != "command/exec/outputDelta":
                    continue
                delta = event.payload
                if not isinstance(delta, CommandExecOutputDeltaNotification) or delta.process_id != self.pid:
                    raise ValueError("unexpected command output")
                target = self.stdout if delta.stream.value == "stdout" else self.stderr
                target.feed_data(base64.b64decode(delta.delta_base64, validate=True))
        except TransportClosedError:
            return


class SandboxClient:
    """复用内核的命令执行协议，每条命令独占连接，关闭时不影响模型轮次。"""

    def __init__(
        self, *, workspace_root: str | os.PathLike[str], platform: str,
        executable: Path | typing.Callable[[str], typing.Awaitable[Path]],
    ) -> None:
        """固定工作区根和内核程序，禁止从命令参数解析执行后端。"""
        self.workspace_root = Path(workspace_root).resolve()
        self.executable = executable
        self.platform = platform
        self._connections: dict[str, tuple[AgentRuntimeClient, SandboxProcess, float]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    def _policy(self, mode: str, extra: Mapping[str, JsonValue] | None) -> JsonObject:
        """只传递能够精确表达的授权，不能把只读转换成工作区可写。"""
        if mode not in {"workspace-read", "read-only", "workspace-write"}:
            raise SandboxProtocolError("sandbox_mode_disabled")
        permissions = extra or {}
        network = permissions.get("network")
        network_access = isinstance(network, dict) and network.get("enabled") is True
        files = permissions.get("file_system")
        roots: list[JsonValue] = [str(self.workspace_root)]
        if files:
            if not isinstance(files, dict) or set(files) - {"read", "write"}:
                raise SandboxProtocolError("unsupported_file_permissions")
            if paths := files.get("write"):
                if mode != "workspace-write" or not isinstance(paths, list):
                    raise SandboxProtocolError("unsupported_file_permissions")
                for path in paths:
                    if not isinstance(path, str) or not Path(path).is_absolute():
                        raise SandboxProtocolError("unsupported_file_permissions")
                    roots.append(path)
        if mode != "workspace-write":
            return {"type": "readOnly", "networkAccess": network_access}
        return {
            "type": "workspaceWrite", "writableRoots": roots, "networkAccess": network_access,
            "excludeSlashTmp": True, "excludeTmpdirEnvVar": True,
        }

    async def spawn(
        self, *, argv: typing.Sequence[str], cwd: str | os.PathLike[str], env: dict[str, str],
        sandbox_mode: str, stdin_open: bool, tty: bool = False, timeout_ms: int = 30000,
        additional_permissions: Mapping[str, JsonValue] | None = None,
        terminal_size: TerminalSize = TerminalSize(),
    ) -> SandboxProcess:
        """在经过验证的工作区内启动 Eidos 受限命令，绝不回退到宿主进程。"""
        if self._closed or (isinstance(self.executable, Path) and not self.executable.is_file()):
            raise SandboxUnavailable("本地内核不可用")
        if not argv or not argv[0]:
            raise SandboxProtocolError("argv_empty")
        directory = Path(cwd).resolve()
        if not directory.is_relative_to(self.workspace_root):
            raise SandboxProtocolError("cwd_outside_workspace_roots")
        streaming = self.platform != "win32"
        if tty and not streaming:
            raise SandboxProtocolError("restricted_pty_unsupported")
        process = SandboxProcess(self, uuid.uuid4().hex)
        params: JsonObject = {
            "command": list(argv), "cwd": str(directory), "env": _command_environment(env),
            "processId": process.pid, "tty": tty, "timeoutMs": timeout_ms,
            "streamStdin": streaming and stdin_open, "streamStdoutStderr": streaming,
            "sandboxPolicy": self._policy(sandbox_mode, additional_permissions),
        }
        if streaming:
            params["disableOutputCap"] = True
        if tty:
            params["size"] = {"rows": terminal_size.rows, "cols": terminal_size.columns}
        ready = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(self._run(process, params, timeout_ms, ready))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        try:
            await ready
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        return process

    async def _run(
        self, process: SandboxProcess, params: JsonObject, timeout_ms: int, ready: asyncio.Future[None],
    ) -> None:
        """使用无模型凭据的独立连接，回执丢失时只报告未知结果，禁止重放。"""
        code = -1
        unknown = True
        try:
            from agent_runtime import (
                AgentRuntimeConfig,
                AgentRuntimeClient,
                __version__ as sdk_version,
            )
            from agent_runtime.errors import InternalRpcError
            from agent_runtime.generated.v2_all import CommandExecResponse

            executable = self.executable if isinstance(self.executable, Path) else await self.executable(sdk_version)
            overrides = ('windows.sandbox="unelevated"',) if self.platform == "win32" else ()
            environment = _command_environment(os.environ)
            with contextlib.ExitStack() as directories:
                home = directories.enter_context(tempfile.TemporaryDirectory(prefix="command-"))
                policy = params["sandboxPolicy"]
                if self.platform == "win32" and isinstance(policy, dict) and policy["type"] == "workspaceWrite":
                    # PowerShell 启动和工具缓存需要可写的临时目录。只在本轮已授权的工作区内分配。
                    scratch = directories.enter_context(
                        tempfile.TemporaryDirectory(dir=self.workspace_root, prefix=".command-")
                    )
                    command_env = params["env"]
                    if isinstance(command_env, dict):
                        params["env"] = {
                            **{k: v for k, v in command_env.items() if k.upper() not in {"TEMP", "TMP", "TMPDIR"}},
                            "TEMP": scratch, "TMP": scratch, "TMPDIR": scratch,
                        }
                config = AgentRuntimeConfig(
                    server_bin=str(executable), home=home, cwd=str(self.workspace_root),
                    env=environment, expected_version=sdk_version, request_timeout=timeout_ms / 1000 + 10,
                    config_overrides=overrides + ("analytics.enabled=false", "check_for_update_on_startup=false"),
                )
                connection = AgentRuntimeClient(config)
                # 请求和输出订阅都可能阻塞到命令结束，不占用负责中断、关闭的默认线程池。
                pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="command")
                reader = None
                try:
                    loop = asyncio.get_running_loop()
                    startup = loop.run_in_executor(pool, connection.start)
                    try:
                        await asyncio.shield(startup)
                    except asyncio.CancelledError:
                        await startup
                        raise
                    await loop.run_in_executor(pool, connection.initialize)
                    deadline = loop.time() + timeout_ms / 1000
                    self._connections[process.pid] = (connection, process, deadline)
                    request = functools.partial(
                        connection.request, "command/exec", params, response_model=CommandExecResponse,
                    )
                    response = loop.run_in_executor(pool, request)
                    reader = asyncio.create_task(process.read_output(connection, pool))
                    ready.set_result(None)
                    try:
                        result = await response
                    except InternalRpcError as error:
                        # Windows 受限命令以 RPC 错误返回超时，连接丢失仍是结果未知。
                        if self.platform != "win32" or error.message != "exec failed: sandbox error: command timed out":
                            raise
                        process.timed_out = True
                        unknown = False
                        process.stderr.feed_data(error.message.encode())
                        return
                    if result.stdout:
                        process.stdout.feed_data(result.stdout.encode())
                    if result.stderr:
                        process.stderr.feed_data(result.stderr.encode())
                    code = result.exit_code
                    unknown = False
                finally:
                    self._connections.pop(process.pid, None)
                    try:
                        await asyncio.to_thread(connection.close)
                        if reader is not None:
                            await reader
                    finally:
                        pool.shutdown(wait=False)
        except Exception as error:
            if not ready.done():
                ready.set_exception(SandboxUnavailable(str(error), stage="handshake"))
            else:
                process.stderr.feed_data(str(error).encode())
        finally:
            if not ready.done():
                ready.cancel()
            process.finish(code, outcome_unknown=unknown)

    async def control(
        self, process_id: str, action: str, *, tty: bool, data: bytes = b"", size: TerminalSize | None = None,
    ) -> None:
        """只向原连接发送控制请求，TTY 中断和 EOF 使用终端控制字节。"""
        from agent_runtime.errors import (
            AgentRuntimeError,
            TransportClosedError,
        )
        from agent_runtime.generated.v2_all import (
            CommandExecResizeResponse,
            CommandExecTerminateResponse,
            CommandExecWriteResponse,
        )

        active = self._connections.get(process_id)
        if active is None:
            if action in {"terminate", "kill"}:
                return
            raise SandboxProtocolError("process_exited", stage="control")
        connection, process, deadline = active
        params: JsonObject = {"processId": process_id}
        try:
            async with asyncio.timeout(5):
                # Windows 由内核按 timeoutMs 终止进程，不支持 command/exec/terminate。
                # 到期时命令调用方和会话清理器共用原请求的终态。
                if (
                    self.platform == "win32" and action in {"terminate", "kill"}
                    and asyncio.get_running_loop().time() >= deadline
                ):
                    await process.wait()
                    return
                if action in {"terminate", "kill"} or (action == "interrupt" and not tty):
                    await asyncio.to_thread(connection.request, "command/exec/terminate", params, response_model=CommandExecTerminateResponse)
                elif action == "resize" and size is not None:
                    params["size"] = {"rows": size.rows, "cols": size.columns}
                    await asyncio.to_thread(connection.request, "command/exec/resize", params, response_model=CommandExecResizeResponse)
                else:
                    if action == "eof" and not tty:
                        params["closeStdin"] = True
                    else:
                        payload = {"interrupt": b"\x03", "eof": b"\x04"}.get(action, data)
                        params["deltaBase64"] = base64.b64encode(payload).decode("ascii")
                    await asyncio.to_thread(connection.request, "command/exec/write", params, response_model=CommandExecWriteResponse)
        except (TimeoutError, TransportClosedError, OSError) as error:
            raise SandboxOutcomeUnknown(str(error), stage="control") from error
        except AgentRuntimeError as error:
            raise SandboxProtocolError("command_control_failed", str(error), stage="control") from error

    async def close(self) -> None:
        """结束剩余命令连接并等待后台任务实际释放。"""
        self._closed = True
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == '__main__':
    pass
