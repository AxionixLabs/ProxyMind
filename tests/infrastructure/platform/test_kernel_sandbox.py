# -*- coding: utf-8 -*-

import asyncio
import base64
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from protocol.eidos.client import EidosClient
from protocol.eidos.errors import TransportClosedError
from protocol.schema.eidos import (
    CommandExecOutputDeltaNotification,
    CommandExecResponse,
    CommandExecTerminateResponse,
    CommandExecWriteResponse,
)

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(sys.platform != "darwin", reason="Requires macOS"),
]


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


async def _command(client: EidosClient, workspace: Path, script: str, *, writable=False, **options):
    policy = {"type": "readOnly", "networkAccess": False}
    if writable:
        policy.update(
            type="workspaceWrite", writableRoots=[str(workspace)], excludeSlashTmp=True, excludeTmpdirEnvVar=True,
        )
    return await client.request("command/exec", {
        "command": ["/bin/sh", "-c", script], "cwd": str(workspace), "timeoutMs": 15000,
        "sandboxPolicy": policy, **options,
    }, response_model=CommandExecResponse)


@pytest.mark.parametrize("writable", [False, True])
async def test_kernel_filesystem_modes(kernel_client, tmp_path, writable):
    workspace = tmp_path / "workspace with spaces-工作区"
    workspace.mkdir()
    result = await _command(kernel_client, workspace, "touch mode-result.txt", writable=writable)
    assert (workspace / "mode-result.txt").exists() is writable
    assert (result.exit_code == 0) is writable
    if writable:
        assert result.stderr == ""
    else:
        assert "Operation not permitted" in result.stderr


async def test_workspace_write_protects_metadata_and_other_temp_directories(kernel_client, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for name in (".git", ".agents", ".agent"):
        (workspace / name).mkdir()
        result = await _command(kernel_client, workspace, f"touch {name}/blocked.txt", writable=True)
        assert result.exit_code != 0
        assert not (workspace / name / "blocked.txt").exists()
        assert "Operation not permitted" in result.stderr

    with tempfile.TemporaryDirectory(prefix="test-kernel-tmp-") as directory:
        target = Path(directory) / "outside.txt"
        result = await _command(kernel_client, workspace, f"touch {shlex.quote(str(target))}", writable=True)
        assert result.exit_code != 0
        assert not target.exists()


async def test_workspace_write_rejects_symlink_escape(kernel_client, tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (workspace / "link").symlink_to(outside, target_is_directory=True)
    result = await _command(kernel_client, workspace, "touch link/escaped.txt", writable=True)
    assert result.exit_code != 0
    assert not (outside / "escaped.txt").exists()
    assert "Operation not permitted" in result.stderr


async def _output(client: EidosClient, process_id: str) -> tuple[str, bytes]:
    """按指定进程读取内核的原生输出事件。"""
    while True:
        event = (await client.next_notification()).payload
        if isinstance(event, CommandExecOutputDeltaNotification) and event.process_id == process_id:
            assert not event.cap_reached
            return event.stream.value, base64.b64decode(event.delta_base64, validate=True)


async def test_kernel_forwards_large_stdout_and_stderr(kernel_client, tmp_path):
    script = (
        "dd if=/dev/zero bs=1024 count=128 2>/dev/null; "
        "dd if=/dev/zero bs=1024 count=128 >&2 2>/dev/null"
    )
    counts = {"stdout": 0, "stderr": 0}
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        command = group.create_task(_command(
            kernel_client, tmp_path, script, processId="large", streamStdoutStderr=True, disableOutputCap=True,
        ))
        while min(counts.values()) < 128 * 1024:
            stream, data = await _output(kernel_client, "large")
            counts[stream] += len(data)
    assert command.result().exit_code == 0
    assert counts == {"stdout": 128 * 1024, "stderr": 128 * 1024}


async def _line(client: EidosClient, process_id: str) -> bytes:
    result = bytearray()
    while b"\n" not in result:
        stream, chunk = await _output(client, process_id)
        assert stream == "stdout"
        result.extend(chunk)
    return result.strip()


async def test_kernel_stdin_eof(kernel_client, tmp_path):
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        command = group.create_task(_command(
            kernel_client, tmp_path, "echo ready; /bin/cat", processId="echo", streamStdin=True, streamStdoutStderr=True,
        ))
        assert await _line(kernel_client, "echo") == b"ready"
        await kernel_client.request("command/exec/write", {
            "processId": "echo", "deltaBase64": base64.b64encode(b"kernel-input\n").decode("ascii"),
        }, response_model=CommandExecWriteResponse)
        await kernel_client.request(
            "command/exec/write", {"processId": "echo", "closeStdin": True}, response_model=CommandExecWriteResponse,
        )
        assert await _line(kernel_client, "echo") == b"kernel-input"
    assert command.result().exit_code == 0


@pytest.mark.parametrize("tty", [False, True], ids=["pipe", "pty"])
async def test_kernel_interrupts_running_command(kernel_client, tmp_path, tty):
    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        command = group.create_task(_command(
            kernel_client, tmp_path, "echo ready; exec /bin/sleep 30", processId="wait", tty=tty,
            streamStdin=True, streamStdoutStderr=True, **({"size": {"rows": 24, "cols": 80}} if tty else {}),
        ))
        assert await _line(kernel_client, "wait") == b"ready"
        if tty:
            await kernel_client.request(
                "command/exec/write", {"processId": "wait", "deltaBase64": "Aw=="}, response_model=CommandExecWriteResponse,
            )
        else:
            await kernel_client.request(
                "command/exec/terminate", {"processId": "wait"}, response_model=CommandExecTerminateResponse,
            )
    assert command.result().exit_code != 0


async def test_kernel_close_finishes_running_processes(kernel_client, tmp_path):
    async with asyncio.timeout(10):
        command = asyncio.create_task(_command(
            kernel_client, tmp_path, "echo $$; exec /bin/sleep 30", processId="close", streamStdoutStderr=True,
        ))
        try:
            pid = int(await _line(kernel_client, "close"))
            await kernel_client.close()
            with pytest.raises(TransportClosedError):
                await command
        finally:
            command.cancel()
            await asyncio.gather(command, return_exceptions=True)
    await asyncio.to_thread(_assert_processes_exit, (pid,))


async def test_management_command_does_not_receive_host_credentials(kernel_client, tmp_path):
    assert "AGENT_MODEL_KEY" not in kernel_client.config.env
    assert "R2_SECRET_ACCESS_KEY" not in kernel_client.config.env
    result = await _command(kernel_client, tmp_path, 'test -z "$AGENT_MODEL_KEY$R2_SECRET_ACCESS_KEY"')
    assert result.exit_code == 0
