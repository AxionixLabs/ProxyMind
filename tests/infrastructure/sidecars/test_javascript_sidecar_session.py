import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from agent.ports.javascript import JavaScriptExecutionError
from infrastructure.sidecars.javascript.protocol import KernelMessage, RunToolMessage
from infrastructure.update.zyra import installer_path
from infrastructure.sidecars.javascript.session import JavaScriptSidecarSession


@pytest.mark.anyio
async def test_session_starts_lazily_and_preserves_cell_state(
    tmp_path: Path,
    repository_root: Path,
) -> None:
    """Session 在首次执行时启动 Kernel，并在后续 Cell 复用上下文。"""
    session = JavaScriptSidecarSession(
        cwd=tmp_path,
        session_id="session-test",
        access_mode="workspace-write",
        installer=installer_path(repository_root),
    )

    async def reject_tool(
        name: str,
        arguments: dict[str, object],
        call_id: str,
    ) -> dict[str, object]:
        raise AssertionError((name, arguments, call_id))

    try:
        assert session._process.process is None
        await session.execute(
            "const answer = 41;",
            timeout_ms=5000,
            call_tool=reject_tool,
        )
        result = await session.execute(
            "console.log(answer + 1);",
            timeout_ms=5000,
            call_tool=reject_tool,
        )
    finally:
        await session.close()

    assert result.output == "42"
    assert session._process.process is None


@pytest.mark.anyio
async def test_startup_cannot_dispatch_tools_or_send_user_code(tmp_path: Path) -> None:
    """就绪前出现工具请求时终止进程，禁止转发脚本或审批。"""
    session = JavaScriptSidecarSession(
        cwd=tmp_path, session_id="probe", access_mode="workspace-write", installer=tmp_path / "installer",
    )
    process = session._process
    delegate = AsyncMock()
    try:
        with (
            patch.object(process, "start"),
            patch.object(process, "write") as write,
            patch.object(process, "read", return_value=RunToolMessage("x", "y", "computer", "{}")),
            patch.object(process, "terminate") as terminate,
        ):
            with pytest.raises(JavaScriptExecutionError, match="startup failed"):
                await session.execute("await computer.reset()", timeout_ms=400, computer_turn="turn", call_tool=delegate)
            write.assert_awaited_once()
            probe = json.loads(write.await_args.args[0])
            assert probe["code"] == "" and "computer_turn" not in probe
            delegate.assert_not_awaited()
            terminate.assert_awaited_once()
    finally:
        await session.close()


@pytest.mark.anyio
async def test_cold_start_does_not_consume_execution_budget(tmp_path: Path, repository_root: Path) -> None:
    """模拟首个回执延迟超过执行预算，验证真正的脚本仍可执行。"""
    session = JavaScriptSidecarSession(
        cwd=tmp_path, session_id="cold", access_mode="workspace-write", installer=installer_path(repository_root),
    )
    read = session._process.read
    cold = True

    async def delayed_read() -> KernelMessage | None:
        """仅延迟进程的第一条响应。"""
        nonlocal cold
        if cold:
            cold = False
            await asyncio.sleep(0.6)
        return await read()

    try:
        with patch.object(session._process, "read", delayed_read):
            result = await session.execute("console.log(42)", timeout_ms=400, call_tool=AsyncMock())
            assert result.output == "42"
    finally:
        await session.close()
