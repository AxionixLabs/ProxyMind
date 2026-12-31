# -*- coding: utf-8 -*-

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from protocol.eidos.client import EidosClient
from protocol.schema.eidos import CommandExecResponse

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.runtime_p0,
    pytest.mark.skipif(os.name != "nt", reason="Requires Windows"),
]


async def _run_process(client: EidosClient, command: str, cwd: Path) -> CommandExecResponse:
    """通过正式协议在 Windows 内核的只读沙箱中执行 PowerShell。"""
    shell = shutil.which("pwsh") or shutil.which("powershell")
    assert shell, "PowerShell is required"
    return await client.request("command/exec", {
        "command": [shell, "-NoProfile", "-Command", command],
        "cwd": str(cwd), "timeoutMs": 10000,
        "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
    }, response_model=CommandExecResponse)


async def test_windows_kernel_non_tty_process_baselines(kernel_client, tmp_path):
    target = tmp_path / "baseline.txt"
    target.write_text("sandbox baseline", encoding="utf-8")
    escaped_target = str(target).replace("'", "''")
    result = await _run_process(kernel_client, f"Get-Content -LiteralPath '{escaped_target}'", tmp_path)
    assert result.exit_code == 0
    assert result.stdout.strip() == "sandbox baseline"
    assert not result.stderr

    result = await _run_process(kernel_client, "exit 7", tmp_path)
    assert result.exit_code == 7
    assert not result.stdout and not result.stderr

    result = await _run_process(kernel_client, "python - <<'PY'", tmp_path)
    assert result.exit_code == 1
    assert not result.stdout
    assert "ParserError" in result.stderr

    result = await _run_process(kernel_client, "Write-Output ('x' * 30000)", tmp_path)
    assert result.exit_code == 0
    assert len(result.stdout) >= 30000
    assert not result.stderr


async def test_windows_kernel_file_read_denial_is_not_startup_failure(kernel_client, tmp_path):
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
    result = await _run_process(
        kernel_client, f"$ErrorActionPreference='Stop'; Get-Content -LiteralPath '{escaped_target}'", tmp_path,
    )
    assert result.exit_code != 0 and result.stderr


async def test_windows_dotnet_write_denial_preserves_execution_evidence(kernel_client, tmp_path):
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
    result = await _run_process(kernel_client, command, workspace)
    assert result.exit_code != 0 and result.stderr
    assert protected_file.read_text(encoding="utf-8") == "unchanged"
