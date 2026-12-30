import asyncio
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from infrastructure.sidecars.javascript.bundle import JavaScriptBundle
from infrastructure.sidecars.javascript.process import JavaScriptSidecarProcess


@pytest.mark.anyio
async def test_worker_uses_only_the_verified_entry_and_private_environment(tmp_path: Path) -> None:
    installer = tmp_path / "zyra"
    bundle = JavaScriptBundle(tmp_path / "node", tmp_path / "worker.js")
    process = JavaScriptSidecarProcess(
        cwd=tmp_path, session_id="sid", access_mode="read-only", installer=installer,
    )
    child = Mock(returncode=None, stderr=None, wait=AsyncMock())
    try:
        with (
            patch("infrastructure.sidecars.javascript.process.resolve_bundle", return_value=bundle) as verify,
            patch.object(asyncio, "create_subprocess_exec", return_value=child) as launch,
        ):
            await process.start()
            await process.start()
            verify.assert_awaited_once_with(installer, install=True)
            launch.assert_awaited_once()
            args, flags = launch.await_args
            assert args == (
                str(bundle.node), *process.node_arguments(), str(bundle.worker), "--node-repl",
            )
            env = flags["env"]
            assert env["NODE_REPL_SESSION_ID"] == "sid"
            assert env["NODE_REPL_TMP_DIR"] == env["TMPDIR"] == env["TMP"] == env["TEMP"]
            assert Path(env["TMPDIR"]).is_dir()
            assert set(env) <= {
                "SystemRoot", "LANG", "LC_ALL", "TZ", "NODE_REPL_NODE_MODULE_DIRS",
                "HOME", "NODE_REPL_SESSION_ID", "NODE_REPL_TMP_DIR", "TMPDIR", "TMP", "TEMP",
            }
    finally:
        await process.close()


@pytest.mark.anyio
async def test_node_arguments_freeze_each_sandbox_mode(
    tmp_path: Path,
) -> None:
    """Node 权限参数必须由创建 Session 时的安全信封决定。"""
    read_only = JavaScriptSidecarProcess(
        cwd=tmp_path,
        session_id="read-only",
        access_mode="read-only",
        installer=tmp_path / "zyra",
    )
    workspace = JavaScriptSidecarProcess(
        cwd=tmp_path,
        session_id="workspace",
        access_mode="workspace-write",
        installer=tmp_path / "zyra",
    )
    unrestricted = JavaScriptSidecarProcess(
        cwd=tmp_path,
        session_id="unrestricted",
        access_mode="danger-full-access",
        installer=tmp_path / "zyra",
    )
    try:
        assert "--permission" in read_only.node_arguments()
        assert f"--allow-fs-write={tmp_path.resolve()}" not in (
            read_only.node_arguments()
        )
        assert f"--allow-fs-write={tmp_path.resolve()}" in (
            workspace.node_arguments()
        )
        assert unrestricted.node_arguments() == ("--experimental-vm-modules",)
    finally:
        await read_only.close()
        await workspace.close()
        await unrestricted.close()
