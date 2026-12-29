# -*- coding: utf-8 -*-

import asyncio
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from agent.adapters.protocol.native_config import NativeRuntime
from infrastructure.platform.sandbox import (
    SandboxClient,
    SandboxProtocolError,
    SandboxUnavailable,
)


@pytest.fixture
def kernel_path(repository_root: Path) -> Path:
    """跳过没有 macOS Eidos 产物的环境。"""
    if sys.platform != "darwin":
        pytest.skip("macOS Eidos integration tests require macOS")
    path = NativeRuntime.discover(repository_root, repository_root).binary
    if path is None or not path.is_file() or not os.access(path, os.X_OK):
        pytest.skip(f"macOS Eidos is unavailable: {path}")
    return path


def _new_client(
    kernel: Path,
    workspace: Path,
) -> SandboxClient:
    """创建指向指定测试工作区的真实 Eidos 客户端。"""
    return SandboxClient(
        workspace_root=workspace,
        executable=kernel,
        platform="darwin",
    )


def _assert_processes_exit(process_ids: tuple[int, ...]) -> None:
    """有界检查本测试启动的进程退出，并清理失败时仍运行的进程。"""
    assert process_ids and all(process_id > 1 for process_id in process_ids)
    remaining = process_ids
    deadline = time.monotonic() + 5
    while remaining and time.monotonic() < deadline:
        running: list[int] = []
        for process_id in remaining:
            status = subprocess.run(
                ["/bin/ps", "-p", str(process_id), "-o", "stat="],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            assert status.returncode in (0, 1), status.stderr
            if status.returncode == 0 and not status.stdout.strip().startswith("Z"):
                running.append(process_id)
        remaining = tuple(running)
        if remaining:
            time.sleep(0.05)
    for process_id in remaining:
        try:
            os.kill(process_id, signal.SIGKILL)
        except ProcessLookupError:
            pass
    assert not remaining, f"processes survived Eidos shutdown: {remaining}"


async def _run_process(
    client: SandboxClient,
    *,
    argv: tuple[str, ...],
    cwd: Path,
    sandbox_mode: str,
    stdin_open: bool = False,
) -> tuple[bytes, bytes, int]:
    """启动 Eidos 进程并收集完整输出。"""
    process = await client.spawn(
        argv=argv,
        cwd=cwd,
        env={},
        sandbox_mode=sandbox_mode,
        stdin_open=stdin_open,
    )
    stdout_task = asyncio.create_task(process.stdout.read())
    stderr_task = asyncio.create_task(process.stderr.read())
    exit_code = await process.wait()
    stdout, stderr = await asyncio.gather(stdout_task, stderr_task)
    return stdout, stderr, exit_code


@pytest.mark.parametrize("sandbox_mode, expected_success", [
    ("read-only", False),
    ("workspace-read", False),
    ("workspace-write", True),
])
def test_kernel_filesystem_modes(
    kernel_path: Path,
    tmp_path: Path,
    sandbox_mode: str,
    expected_success: bool,
) -> None:
    """验证三种受限模式对工作区写入的实际效果。"""

    async def run() -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        target = workspace / "mode-result.txt"
        client = _new_client(kernel_path, workspace)
        try:
            _, stderr, exit_code = await _run_process(
                client,
                argv=("/bin/sh", "-c", "touch mode-result.txt"),
                cwd=workspace,
                sandbox_mode=sandbox_mode,
            )
            assert target.exists() is expected_success
            assert (exit_code == 0) is expected_success
            if expected_success:
                assert stderr == b""
            else:
                assert b"Operation not permitted" in stderr
        finally:
            await client.close()

    asyncio.run(run())


def test_kernel_handles_workspace_path_characters(
    kernel_path: Path,
    tmp_path: Path,
) -> None:
    """验证带空格和非 ASCII 字符的工作区路径可正常传递。"""

    async def run() -> None:
        workspace = tmp_path / "workspace with spaces-工作区"
        workspace.mkdir()
        target = workspace / "path-result.txt"
        client = _new_client(kernel_path, workspace)
        try:
            _, stderr, exit_code = await _run_process(
                client,
                argv=("/bin/sh", "-c", "touch path-result.txt"),
                cwd=workspace,
                sandbox_mode="workspace-write",
            )
            assert exit_code == 0
            assert stderr == b""
            assert target.exists()
        finally:
            await client.close()

    asyncio.run(run())


def test_kernel_forwards_large_stdout_and_stderr(
    kernel_path: Path,
    tmp_path: Path,
) -> None:
    """验证较大的双向输出不会阻塞 Eidos 事件读取。"""

    async def run() -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        client = _new_client(kernel_path, workspace)
        try:
            stdout, stderr, exit_code = await _run_process(
                client,
                argv=(
                    "/bin/sh",
                    "-c",
                    "dd if=/dev/zero bs=1024 count=128 2>/dev/null; "
                    "dd if=/dev/zero bs=1024 count=128 >&2 2>/dev/null",
                ),
                cwd=workspace,
                sandbox_mode="read-only",
            )
            assert exit_code == 0
            assert len(stdout) == 128 * 1024
            assert len(stderr) == 128 * 1024
        finally:
            await client.close()

    asyncio.run(run())


def test_workspace_write_protects_metadata_and_other_temp_directories(
    kernel_path: Path,
    tmp_path: Path,
) -> None:
    """验证工作区授权不会扩展到整个临时目录或受保护元数据。"""

    async def run() -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        for name in (".git", ".agents", ".agent"):
            (workspace / name).mkdir()

        with tempfile.TemporaryDirectory(prefix="test-kernel-tmp-") as temp_name:
            temp_target = Path(temp_name) / "created.txt"
            client = _new_client(kernel_path, workspace)
            try:
                _, _, temp_exit = await _run_process(
                    client,
                    argv=("/bin/sh", "-c", f"touch {temp_target}"),
                    cwd=workspace,
                    sandbox_mode="workspace-write",
                )
                assert temp_exit != 0
                assert not temp_target.exists()

                for name in (".git", ".agents", ".agent"):
                    target = workspace / name / "blocked.txt"
                    _, stderr, exit_code = await _run_process(
                        client,
                        argv=("/bin/sh", "-c", f"touch {name}/blocked.txt"),
                        cwd=workspace,
                        sandbox_mode="workspace-write",
                    )
                    assert exit_code != 0
                    assert not target.exists()
                    assert b"Operation not permitted" in stderr
            finally:
                await client.close()

    asyncio.run(run())


def test_workspace_write_rejects_symlink_escape(
    kernel_path: Path,
) -> None:
    """验证工作区内的 symlink 不能把写入导向工作区外。"""
    with tempfile.TemporaryDirectory(
        prefix="test-kernel-symlink-",
        dir=Path.cwd().parent,
    ) as name:
        root = Path(name)
        workspace = root / "workspace"
        outside = root / "outside"
        workspace.mkdir()
        outside.mkdir()
        (workspace / "link").symlink_to(outside, target_is_directory=True)
        target = outside / "escaped.txt"

        async def run() -> None:
            client = _new_client(kernel_path, workspace)
            try:
                _, stderr, exit_code = await _run_process(
                    client,
                    argv=("/bin/sh", "-c", "touch link/escaped.txt"),
                    cwd=workspace,
                    sandbox_mode="workspace-write",
                )
                assert exit_code != 0
                assert not target.exists()
                assert b"Operation not permitted" in stderr
            finally:
                await client.close()

        asyncio.run(run())


def test_kernel_stdin_eof_and_terminate(
    kernel_path: Path,
    tmp_path: Path,
) -> None:
    """验证 stdin/eof 和 terminate 控制请求。"""

    async def run() -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        client = _new_client(kernel_path, workspace)
        try:
            process = await client.spawn(
                argv=("/bin/sh", "-c", "read value; printf 'value=%s' \"$value\""),
                cwd=workspace,
                env={},
                sandbox_mode="read-only",
                stdin_open=True,
            )
            await client.control(process.pid, "write", tty=False, data=b"kernel-input\n")
            await client.control(process.pid, "eof", tty=False)
            stdout_task = asyncio.create_task(process.stdout.read())
            stderr_task = asyncio.create_task(process.stderr.read())
            exit_code = await process.wait()
            stdout, stderr = await asyncio.gather(stdout_task, stderr_task)
            assert exit_code == 0
            assert stdout == b"value=kernel-input"
            assert stderr == b""

            long_running = await client.spawn(
                argv=("/bin/sh", "-c", "echo ready; exec /bin/sleep 30"),
                cwd=workspace,
                env={},
                sandbox_mode="read-only",
                stdin_open=False,
            )
            assert await asyncio.wait_for(long_running.stdout.readline(), 5) == b"ready\n"
            await client.control(long_running.pid, "terminate", tty=False)
            assert await long_running.wait() != 0
        finally:
            await client.close()

    asyncio.run(run())


@pytest.mark.anyio
@pytest.mark.parametrize("tty", (False, True), ids=("pipe", "pty"))
async def test_kernel_interrupts_running_command(
    kernel_path: Path,
    tmp_path: Path,
    tty: bool,
) -> None:
    client = _new_client(kernel_path, tmp_path)
    try:
        process = await client.spawn(
            argv=("/bin/sh", "-c", "printf 'ready\\n'; exec /bin/sleep 30"),
            cwd=tmp_path,
            env={},
            sandbox_mode="read-only",
            stdin_open=True,
            tty=tty,
            timeout_ms=15000,
        )
        async with asyncio.timeout(5):
            ready = bytearray()
            while not ready.endswith(b"\n"):
                chunk = await process.stdout.read(1)
                assert chunk, "command exited before it was ready for interrupt"
                ready.extend(chunk)
            assert bytes(ready).strip() == b"ready"
            await client.control(process.pid, "interrupt", tty=tty)
            assert await process.wait() != 0
    finally:
        await client.close()


def test_kernel_close_finishes_running_processes(
    kernel_path: Path,
    tmp_path: Path,
) -> None:
    """验证关闭 Eidos 时同时收束逻辑进程和实际 OS 进程。"""

    async def run() -> tuple[int]:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        client = _new_client(kernel_path, workspace)
        try:
            process = await client.spawn(
                argv=("/bin/sh", "-c", "printf '%s\\n' $$; exec /bin/sleep 30"),
                cwd=workspace,
                env={},
                sandbox_mode="read-only",
                stdin_open=False,
                timeout_ms=15000,
            )
            async with asyncio.timeout(5):
                process_id_bytes = bytearray()
                while not process_id_bytes.endswith(b"\n"):
                    chunk = await process.stdout.read(1)
                    assert chunk, "command exited before reporting its PID"
                    process_id_bytes.extend(chunk)
            command_pid = int(process_id_bytes.strip())
            await client.close()
            assert await asyncio.wait_for(process.wait(), timeout=5) != 0
            return (command_pid,)
        finally:
            await client.close()

    _assert_processes_exit(asyncio.run(run()))


@pytest.mark.anyio
async def test_kernel_rejects_invalid_requests_before_execution(kernel_path, tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    client = _new_client(kernel_path, root)
    for cwd, mode, reason in (
        (tmp_path, "workspace-write", "cwd_outside_workspace_roots"),
        (root, "danger-full-access", "sandbox_mode_disabled"),
    ):
        with pytest.raises(SandboxProtocolError, match=reason):
            await client.spawn(
                argv=("/usr/bin/touch", "invalid"), cwd=cwd, env={}, sandbox_mode=mode, stdin_open=False,
            )
        assert not (cwd / "invalid").exists()
    await client.close()
    with pytest.raises(SandboxUnavailable):
        await client.spawn(argv=("/bin/true",), cwd=root, env={}, sandbox_mode="read-only", stdin_open=False)


@pytest.mark.anyio
async def test_restricted_command_does_not_receive_host_credentials(kernel_path, tmp_path):
    client = _new_client(kernel_path, tmp_path)
    try:
        process = await client.spawn(
            argv=("/bin/sh", "-c", 'test -z "$AGENT_MODEL_KEY$R2_SECRET_ACCESS_KEY"'),
            cwd=tmp_path,
            env={"AGENT_MODEL_KEY": "test-only", "R2_SECRET_ACCESS_KEY": "test-only"},
            sandbox_mode="read-only", stdin_open=False,
        )
        assert await process.wait() == 0
        assert not process.execution_outcome_unknown
    finally:
        await client.close()
