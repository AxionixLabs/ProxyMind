from pathlib import Path
from unittest.mock import patch

import pytest

from agent.ports.javascript import JavaScriptExecutionError
from infrastructure.sidecars.javascript.bundle import resolve_bundle
from infrastructure.sidecars.javascript.provider import JavaScriptSidecarProvider
from infrastructure.update import zyra


@pytest.mark.anyio
async def test_startup_check_is_local_per_provider_and_rechecked_at_launch(tmp_path: Path) -> None:
    installer = tmp_path / zyra.INSTALLER
    with patch("infrastructure.sidecars.javascript.provider.installer_path", side_effect=[
        installer, tmp_path / "other" / zyra.INSTALLER,
    ]):
        first = JavaScriptSidecarProvider(tmp_path)
        second = JavaScriptSidecarProvider(tmp_path)
    with patch.object(zyra.RuntimeSource, "invoke") as invoke:
        assert not first.can_start
        installer.touch(mode=0o700)
        installer.write_bytes(b"test installer")
        assert first.can_start
        assert not second.can_start
        assert first._sessions == {}
        installer.unlink()
        with pytest.raises(JavaScriptExecutionError, match="ZYRA_BIN"):
            await resolve_bundle(first.installer, install=False)
        assert not first.can_start
        installer.touch(mode=0o700)
        installer.write_bytes(b"test installer")
        await first.close()
        await second.close()
        assert not first.can_start
        invoke.assert_not_called()


@pytest.mark.anyio
async def test_provider_checks_runtime_without_creating_session(
    tmp_path: Path,
) -> None:
    """可用性检查不得提前创建 Session 或启动持久 Kernel。"""
    provider = JavaScriptSidecarProvider(tmp_path)
    try:
        await resolve_bundle(provider.installer, install=False)
        assert provider._sessions == {}
    finally:
        await provider.close()


@pytest.mark.anyio
async def test_provider_close_is_idempotent(tmp_path: Path) -> None:
    """Provider 总关闭可以被应用生命周期重复调用。"""
    provider = JavaScriptSidecarProvider(tmp_path)

    await provider.close()
    await provider.close()
