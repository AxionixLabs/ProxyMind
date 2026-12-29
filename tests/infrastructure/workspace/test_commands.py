from pathlib import Path
from unittest.mock import patch

import pytest

from infrastructure.platform.process_capture import (
    CapturedProcessResult,
    ProcessCapture,
)
from infrastructure.platform.process_sessions import ProcessSessionManager
from infrastructure.workspace.runtime import WorkspaceCoding


@pytest.mark.anyio
@pytest.mark.parametrize("tool", ["shell_command", "exec_command"])
async def test_command_does_not_claim_unobserved_file_changes(tmp_path: Path, tool: str) -> None:
    coding = WorkspaceCoding(tmp_path, process_sessions=ProcessSessionManager())
    try:
        execute = coding.shell_command if tool == "shell_command" else coding.exec_command
        result = await execute(command="echo changed > marker.txt")
    finally:
        await coding.close()

    assert result["ok"] and result["data"]["exit_code"] == 0
    assert (tmp_path / "marker.txt").stat().st_size > 0
    assert result["data"].keys().isdisjoint({
        "file_audit_enabled", "file_audit_mode", "shell_file_changes", "shell_write_detected",
    })


@pytest.mark.anyio
@pytest.mark.parametrize(("timeout", "output_limit"), [(299, 24_000), (300, 12_000)])
async def test_shell_output_limit_tracks_requested_timeout(
    tmp_path: Path, timeout: int, output_limit: int,
) -> None:
    coding = WorkspaceCoding(tmp_path, process_sessions=ProcessSessionManager())
    capture = CapturedProcessResult(
        exit_code=0, stdout=b"x" * 15_000, stderr=b"", output_records=(),
        stdout_dropped=0, stderr_dropped=0, timed_out=False, elapsed_ms=1,
    )
    try:
        with patch.object(ProcessCapture, "run_shell", return_value=capture) as run:
            result = await coding.shell_command(command="echo test", timeout_sec=timeout)
    finally:
        await coding.close()

    assert result["ok"]
    data = result["data"]
    assert run.await_args.kwargs["timeout_sec"] == data["timeout_sec"] == timeout
    assert data["output_limit"] == output_limit
    assert data["long_task"] is (timeout >= 300)
    assert data["stdout_truncated"] is (len(capture.stdout) > output_limit)
    assert data["stdout"].count("x") == min(output_limit, len(capture.stdout))
    assert data["execution_target"] == "local"


@pytest.mark.anyio
@pytest.mark.parametrize("tool", ["shell_command", "exec_command"])
async def test_restricted_command_requires_sandbox(tmp_path: Path, tool: str) -> None:
    coding = WorkspaceCoding(tmp_path, process_sessions=ProcessSessionManager())
    try:
        execute = coding.shell_command if tool == "shell_command" else coding.exec_command
        result = await execute(command="echo test", sandbox_mode="read-only")
    finally:
        await coding.close()

    assert not result["ok"]
    assert result["data"]["reason"] == "sandbox_unavailable"
