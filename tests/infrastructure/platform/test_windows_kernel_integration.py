import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from infrastructure.config.paths import ApplicationLayout
from infrastructure.config.paths import resolve_application_layout
from infrastructure.platform.sandbox import SandboxClient
from agent.adapters.protocol.native_config import NativeRuntime
from infrastructure.platform.shell_runtime import ShellRuntimeResolver


pytestmark = pytest.mark.runtime_p0


def _windows_sandbox_layout_or_skip(repository_root: Path) -> ApplicationLayout:
    """返回绑定真实 Windows Eidos 产物的应用布局。"""
    if os.name != "nt":
        pytest.skip("Windows Eidos integration requires Windows")
    layout = resolve_application_layout(
        entry_file=repository_root / "main.py",
        argv0="main.py",
        platform="win32",
    )
    kernel = NativeRuntime.discover(layout.root, repository_root).binary
    if kernel is None or not kernel.is_file():
        pytest.skip(f"Windows Eidos is unavailable: {kernel}")
    return layout


def _new_windows_client(
    workspace: Path,
    repository_root: Path,
) -> SandboxClient:
    """创建显式绑定应用布局的真实 Windows Eidos 客户端。"""
    layout = _windows_sandbox_layout_or_skip(repository_root)
    return SandboxClient(
        workspace_root=workspace,
        executable=NativeRuntime.discover(layout.root, workspace).resolve_binary,
        platform=layout.platform,
    )


async def _run_process(
    client: SandboxClient,
    *,
    command: str,
    cwd: Path,
    timeout_ms: int = 10000,
) -> tuple[bytes, bytes, int]:
    """通过真实 Eidos 执行 PowerShell 并完整收束双流。"""
    env = os.environ.copy()
    runtime = ShellRuntimeResolver.resolve(env=env)
    process = await client.spawn(
        argv=(*runtime.prefix, command),
        cwd=cwd,
        env=env,
        sandbox_mode="workspace-read",
        stdin_open=False,
        timeout_ms=timeout_ms,
    )
    stdout_task = asyncio.create_task(process.stdout.read())
    stderr_task = asyncio.create_task(process.stderr.read())
    exit_code = await asyncio.wait_for(process.wait(), timeout=15)
    stdout, stderr = await asyncio.gather(stdout_task, stderr_task)
    return stdout, stderr, exit_code


@pytest.mark.anyio
async def test_windows_kernel_non_tty_process_baselines(
    tmp_path: Path,
    repository_root: Path,
) -> None:
    """固定真实 Eidos 的读取、失败、解析和大输出事实。"""
    target = tmp_path / "baseline.txt"
    target.write_text("sandbox baseline", encoding="utf-8")
    escaped_target = str(target).replace("'", "''")
    client = _new_windows_client(tmp_path, repository_root)

    try:
        stdout, stderr, exit_code = await _run_process(
            client,
            command=f"Get-Content -LiteralPath '{escaped_target}'",
            cwd=tmp_path,
        )
        assert exit_code == 0
        assert stdout.decode("utf-8").strip() == "sandbox baseline"
        assert stderr == b""

        stdout, stderr, exit_code = await _run_process(
            client,
            command="exit 7",
            cwd=tmp_path,
        )
        assert exit_code == 7
        assert stdout == b""
        assert stderr == b""

        stdout, stderr, exit_code = await _run_process(
            client,
            command="python - <<'PY'",
            cwd=tmp_path,
        )
        assert exit_code == 1
        assert stdout == b""
        assert b"ParserError" in stderr

        stdout, stderr, exit_code = await _run_process(
            client,
            command="Write-Output ('x' * 30000)",
            cwd=tmp_path,
        )
        assert exit_code == 0
        assert len(stdout) >= 30000
        assert stderr == b""
    finally:
        await client.close()


@pytest.mark.anyio
async def test_windows_kernel_file_read_denial_is_not_startup_failure(
    tmp_path: Path,
    repository_root: Path,
) -> None:
    """验证进程启动后的文件读取拒绝保留推断证据而非启动错误。"""
    client = _new_windows_client(tmp_path, repository_root)
    try:
        protected_file = tmp_path / "拒绝读取.txt"
        protected_file.write_text("private fixture", encoding="utf-8")
        # 只拒绝临时文件的数据读取，保留属性查询与测试清理权限。
        subprocess.run(
            ["icacls.exe", str(protected_file), "/deny", "*S-1-1-0:(RD)"],
            check=True, capture_output=True,
        )
        with pytest.raises(PermissionError):
            protected_file.read_bytes()
        escaped_target = str(protected_file).replace("'", "''")
        _, stderr, code = await _run_process(
            client, command=f"$ErrorActionPreference='Stop'; Get-Content -LiteralPath '{escaped_target}'", cwd=tmp_path,
        )
        assert code != 0 and stderr
    finally:
        await client.close()


@pytest.mark.anyio
async def test_windows_dotnet_write_denial_preserves_execution_evidence(
    tmp_path: Path,
    repository_root: Path,
) -> None:
    workspace = tmp_path / "工作区 空格"
    protected_directory = workspace / ".git"
    protected_directory.mkdir(parents=True)
    protected_file = protected_directory / "受保护.txt"
    protected_file.write_text("unchanged", encoding="utf-8")
    escaped_target = str(protected_file).replace("'", "''")
    command = (
        "$ErrorActionPreference='Stop'; "
        f"[System.IO.File]::WriteAllText('{escaped_target}', 'must-not-write')"
    )
    client = _new_windows_client(workspace, repository_root)
    try:
        _, stderr, code = await _run_process(client, command=command, cwd=workspace)
        assert code != 0 and stderr
        assert protected_file.read_text(encoding="utf-8") == "unchanged"
    finally:
        await client.close()
