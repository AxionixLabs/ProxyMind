# -*- coding: utf-8 -*-

import asyncio
import hashlib
import io
import threading
import zipfile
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
from infrastructure.errors import AppError
from infrastructure.services.runtime_setup import resolve_service_runtime
from infrastructure.services.server_manager import ServerManage
from infrastructure.update.assets import ToolServiceInstaller
from infrastructure.update.runtime import Upgrade
from protocol.schema.runtime_manifest import RuntimeManifest
from tests.fixtures import public_identifiers as published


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


def service_release(platform: str, version: str = "1.0") -> tuple[RuntimeManifest, bytes]:
    output = io.BytesIO()
    if platform == "darwin":
        entry = f"{published.MACOS_SERVICE_BUNDLE}/Contents/MacOS/{published.SERVICE_COMPONENT}"
    else:
        entry = f"{published.WINDOWS_SERVICE_DIRECTORY}/{published.SERVICE_COMPONENT}.exe"
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(entry, version)
    body = output.getvalue()
    manifest = RuntimeManifest.model_validate({
        "host": "agent-client", "service": published.SERVICE_COMPONENT, "station": platform,
        "arch": "arm64" if platform == "darwin" else "x64", "channel": "stable",
        "version": version, "build": "fixture", "published_at": "2026-12-01", "notes": "",
        "package": {"filename": "service.zip", "size": len(body),
                    "hash": hashlib.sha256(body).hexdigest(), "updated_at": "2026-12-01",
                    "url": "https://example.test/service.zip?signature=private"},
    })
    return manifest, body


@pytest.mark.anyio
@pytest.mark.parametrize("platform", ["win32", "darwin"])
async def test_service_download_uses_versioned_cache_and_late_launch(tmp_path: Path, platform: str) -> None:
    root = tmp_path / "runtimes"
    remote, body = service_release(platform)
    spec = resolve_service_runtime(platform=platform, cache_root=root, level="INFO", packaged=True)
    assert spec.executable is None
    assert not root.exists()
    manager = ServerManage(lambda: spec.launch_command)

    async def download(**kwargs):
        kwargs["archive_path"].write_bytes(body)
        kwargs["state"]["done"] = len(body)
        return len(body), hashlib.sha256(body).hexdigest()

    try:
        with (
            patch("infrastructure.update.installer.fetch_manifest", return_value=remote) as fetch,
            patch.object(Upgrade, "download_archive", side_effect=download) as transfer,
        ):
            with pytest.raises(AppError, match="verified"):
                await manager.spawn()
            progress = AsyncMock()
            assert await spec.installer.prepare(explicit_upgrade=False, progress=progress)
            assert progress.start.await_args.args[0]["final_label"] == "complete"
            progress.stop.assert_awaited_once()
            fetch.assert_awaited_once_with(published.SERVICE_COMPONENT, station=platform, arch=remote.arch)
            base = root / "tool-service" / ("win-x64" if platform == "win32" else "macos-arm64")
            version = base / f"1.0-{remote.package.hash[:16]}"
            entry = version / spec.installer.entry
            assert entry.read_bytes() == b"1.0"
            assert "signature" not in (base / "current.json").read_text()
            assert not (root / "cua").exists()
            assert spec.executable == str(entry)
            with patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as spawn:
                await manager.spawn()
                assert spawn.await_args.args == (str(entry), "--level", "INFO")
            second = ToolServiceInstaller(root / "tool-service", platform=platform)
            assert not await second.prepare(explicit_upgrade=False, progress=None)
            fetch.assert_awaited_once()
            transfer.assert_awaited_once()
            fetch.return_value, body = service_release(platform, "2.0")
            assert await second.prepare(explicit_upgrade=True, progress=None)
            assert second.selected is not None and second.selected.read_bytes() == b"2.0"
            assert spec.launch_command[0] == str(entry) and entry.is_file()
            current = (base / "current.json").read_bytes()
            fetch.return_value, _ = service_release(platform, "3.0")
            with pytest.raises(AppError, match="SHA-256"):
                await second.prepare(explicit_upgrade=True, progress=None)
            assert (base / "current.json").read_bytes() == current
            assert not list(base.glob(".install-*"))
            second.selected.write_bytes(b"tampered")
            fresh = ToolServiceInstaller(root / "tool-service", platform=platform)
            with pytest.raises(AppError, match="damaged"):
                await fresh.prepare(explicit_upgrade=False, progress=None)
            assert fresh.selected is None
    finally:
        await manager.close()


@pytest.mark.anyio
async def test_install_cancellation_waits_for_threaded_phase(tmp_path: Path) -> None:
    phase_started = threading.Event()
    release_phase = threading.Event()
    remote, body = service_release("win32")
    installer = ToolServiceInstaller(tmp_path, platform="win32")

    async def download_archive(**kwargs):
        kwargs["archive_path"].write_bytes(body)
        return len(body), remote.package.hash

    extract = installer._extract

    def extract_runtime(archive: Path, runtime: Path) -> None:
        phase_started.set()
        assert release_phase.wait(timeout=3.0)
        extract(archive, runtime)

    with (
        patch("infrastructure.update.installer.fetch_manifest", return_value=remote),
        patch.object(Upgrade, "download_archive", side_effect=download_archive),
        patch.object(installer, "_extract", side_effect=extract_runtime),
    ):
        task = asyncio.create_task(installer.prepare(explicit_upgrade=True, progress=None))
        assert await asyncio.to_thread(phase_started.wait, 2.0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        assert list(installer.root.glob(".install-*"))
        release_phase.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert not list(installer.root.glob(".install-*"))
    assert not (installer.root / "current.json").exists()
