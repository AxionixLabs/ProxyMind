# -*- coding: utf-8 -*-

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    patch,
)

import pytest

from frontends.terminal import (
    TerminalDownloadRenderer,
    download_renderer,
)
from frontends.tool_service.runtime import prepare_service_runtime
from infrastructure.errors import AppError
from infrastructure.services.runtime_context import ServiceRuntimeContext
from infrastructure.services.runtime_setup import resolve_service_runtime
from infrastructure.services.server_manager import ServerManage
from infrastructure.update.assets import ToolServiceInstaller
from infrastructure.update.zyra import RuntimeSource
from metadata import const
from tests.fixtures import public_identifiers as published
from tests.fixtures.entry_permissions import track_entry_permissions


@pytest.mark.anyio
@pytest.mark.parametrize("stage", ["ready", "cancelled", "failed"])
async def test_download_can_stop_before_first_frame(stage: str) -> None:
    stopped = asyncio.Event()
    stopped.set()
    await TerminalDownloadRenderer().download_animation({"stage": stage}, stopped)


@pytest.mark.anyio
async def test_download_animation_remains_the_terminal_design_boundary(
    monkeypatch,
) -> None:
    render = AsyncMock()
    console = object()
    stop_event = asyncio.Event()
    state = {"stage": "downloading"}
    monkeypatch.setattr(download_renderer, "download_animation", render)

    await TerminalDownloadRenderer(console=console).download_animation(
        state,
        stop_event,
    )

    render.assert_awaited_once_with(
        console=console,
        state=state,
        stop_event=stop_event,
    )


def service_release(root: Path, platform: str, version: str = "1.0.0") -> bytes:
    digest = str(version[0]) * 64
    directory = root / digest
    if platform == "darwin":
        entry = directory / published.MACOS_SERVICE_BUNDLE / "Contents/MacOS" / published.SERVICE_COMPONENT
    else:
        entry = directory / published.WINDOWS_SERVICE_DIRECTORY / f"{published.SERVICE_COMPONENT}.exe"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(version, encoding="utf-8")
    entry.chmod(0o755)
    return json.dumps({
        "component": published.SERVICE_COMPONENT, "target": "win32-x64" if platform == "win32" else "darwin-arm64",
        "version": version, "manifestSha256": digest, "root": str(directory), "entry": str(entry),
    }).encode()


@pytest.mark.anyio
@pytest.mark.parametrize("platform", ["win32", "darwin"])
async def test_service_download_uses_versioned_cache_and_late_launch(
    tmp_path: Path, platform: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    if platform == "darwin":
        track_entry_permissions(monkeypatch, published.SERVICE_COMPONENT)
    root = tmp_path / "runtimes"
    first = service_release(tmp_path, platform)
    next_release = service_release(tmp_path, platform, "2.0.0")
    spec = resolve_service_runtime(platform=platform, cache_root=root, level="INFO", packaged=True)
    context = ServiceRuntimeContext(
        spec=spec, platform=platform, packaged=True, app_desc=const.APP_DESC,
    )
    host_path = os.environ.get("PATH")
    assert spec.executable is None
    assert not root.exists()
    manager = ServerManage(spec)

    async def invoke(action, **kwargs):
        if action == "verify":
            return None
        assert action == "ensure"
        kwargs["progress"].update(done=128, total=128)
        return first

    try:
        with patch.object(RuntimeSource, "invoke", side_effect=invoke) as command:
            with pytest.raises(AppError, match="verified"):
                await manager.spawn()
            progress = AsyncMock()
            assert await prepare_service_runtime(context, progress=progress)
            assert os.environ.get("PATH") == host_path
            assert progress.start.await_args.args[0]["final_label"] == "complete"
            progress.stop.assert_awaited_once()
            assert [call.args[0] for call in command.await_args_list] == ["verify", "ensure"]
            entry = tmp_path / ("1" * 64) / spec.installer.entry
            assert spec.executable == str(entry)
            assert not (root / "cua").exists()
            with patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as spawn:
                await manager.spawn()
                assert spawn.await_args.args == (str(entry), "--level", "INFO")
                assert os.environ.get("PATH") == host_path
        second = ToolServiceInstaller(root / "tool-service", platform=platform)
        assert second.current_path() == entry and second.selected is None
        with (
            patch.object(RuntimeSource, "invoke", side_effect=[first, next_release, next_release, None]) as command,
            patch.object(RuntimeSource, "schedule") as schedule,
        ):
            assert not await second.prepare(explicit_upgrade=False, progress=None)
            schedule.assert_called_once()
            assert await second.prepare(explicit_upgrade=True, progress=None)
            assert second.selected is not None and second.selected.read_bytes() == b"2.0.0"
            assert spec.launch_command[0] == str(entry) and entry.is_file()
            assert [call.args[0] for call in command.await_args_list] == ["verify", "prepare", "activate"]
            assert command.await_args.kwargs["candidate"] == "2" * 64
            with pytest.raises(AppError, match="prepare"):
                await second.prepare(explicit_upgrade=True, progress=None)
            assert second.selected.read_bytes() == b"2.0.0"
        fresh = ToolServiceInstaller(root / "tool-service", platform=platform)
        with patch.object(RuntimeSource, "invoke", return_value=None) as command:
            with pytest.raises(AppError, match="damaged"):
                await fresh.prepare(explicit_upgrade=False, progress=None)
            command.assert_awaited_once_with("verify")
            assert fresh.selected is None and fresh.current_path() is None
    finally:
        await manager.close()


@pytest.mark.anyio
@pytest.mark.parametrize("version", ["0.1.0", "0.1.99", "0.2.0-dev", "0.2", "0.2.0+untrusted"])
async def test_service_credentials_never_go_to_old_or_unversioned_binaries(tmp_path: Path, version: str) -> None:
    installer = ToolServiceInstaller(tmp_path)
    data = service_release(tmp_path, "win32", version)
    with patch.object(RuntimeSource, "invoke", return_value=data) as invoke:
        with pytest.raises(AppError, match="0.2.0"):
            await installer.prepare(explicit_upgrade=True, progress=None)
        assert installer.selected is None and installer.current_path() is None
        assert [call.args[0] for call in invoke.await_args_list] == ["prepare"]


@pytest.mark.anyio
async def test_active_service_path_cannot_come_from_unverified_preview(tmp_path: Path) -> None:
    installer = ToolServiceInstaller(tmp_path)
    data = service_release(tmp_path, "win32", "0.2.0")
    directory = tmp_path / ("0" * 64)
    installer.root.mkdir(parents=True)
    installer._preview.write_text(str(directory), encoding="utf-8")
    assert installer.current_path() == directory / installer.entry
    assert installer.selected is None
    changed_entry = json.dumps({**json.loads(data), "entry": str(tmp_path / "untrusted")}).encode()
    with patch.object(RuntimeSource, "invoke", return_value=changed_entry) as command:
        with pytest.raises(AppError, match="executable"):
            await installer.prepare(explicit_upgrade=False, progress=None)
        assert installer.selected is None
        command.assert_awaited_once_with("verify")


@pytest.mark.anyio
async def test_replaced_installer_rechecks_before_first_download(tmp_path: Path) -> None:
    binary = tmp_path / "zyra.exe"
    binary.write_bytes(b"old signing policy")
    package = service_release(tmp_path, "win32", "0.2.0")
    with (
        patch("infrastructure.update.installer.installer_path", return_value=binary),
        patch.object(RuntimeSource, "invoke", side_effect=[None, package, None, package]) as invoke,
    ):
        first = ToolServiceInstaller(tmp_path)
        await first.prepare(explicit_upgrade=False, progress=None)
        assert ToolServiceInstaller(tmp_path).current_path() == first.selected
        binary.write_bytes(b"newer minimum sequence")
        second = ToolServiceInstaller(tmp_path)
        assert second.current_path() is None
        assert await second.prepare(explicit_upgrade=False, progress=None)
        assert second.selected == first.selected
        assert [call.args[0] for call in invoke.await_args_list] == ["verify", "ensure", "verify", "ensure"]
