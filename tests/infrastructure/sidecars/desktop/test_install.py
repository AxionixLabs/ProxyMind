import asyncio
import hashlib
import io
import json
import stat
import zipfile
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    patch,
)

import pytest

from infrastructure.errors import AppError
from infrastructure.sidecars.desktop.install import DesktopRuntimeInstaller
from infrastructure.update.runtime import Upgrade
from infrastructure.update.zyra import RuntimeSource


@pytest.fixture
def archive_bytes() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("desktop-sidecar.exe", "desktop-sidecar.dll", "desktop-sidecar.deps.json", "coreclr.dll",
                     "hostfxr.dll", "hostpolicy.dll", "System.Private.CoreLib.dll", "PresentationFramework.dll",
                     "zh-Hans/resources.dll"):
            archive.writestr(name, b"self-contained fixture")
        archive.writestr("desktop-sidecar.runtimeconfig.json", json.dumps({"runtimeOptions": {"includedFrameworks": [
            {"name": "Microsoft.NETCore.App"}, {"name": "Microsoft.WindowsDesktop.App"},
        ]}}))
    return output.getvalue()


@pytest.fixture
def receipt(tmp_path: Path, archive_bytes: bytes) -> bytes:
    digest = hashlib.sha256(archive_bytes).hexdigest()
    directory = tmp_path / digest
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        archive.extractall(directory)
    return json.dumps({
        "component": "cua", "target": "win32-x64", "version": "1.0.0", "manifestSha256": digest,
        "root": str(directory), "entry": str(directory / "desktop-sidecar.exe"),
    }).encode()


@pytest.mark.anyio
async def test_lazy_install_and_offline_reuse_pin_running_session(tmp_path: Path, receipt: bytes) -> None:
    progress = AsyncMock()
    installer = DesktopRuntimeInstaller(tmp_path, progress=progress)
    data = [None, receipt, receipt]

    async def invoke(action, **kwargs):
        if action == "ensure":
            kwargs["progress"].update(done=128, total=128)
        return data.pop(0)

    with (
        patch.object(RuntimeSource, "invoke", side_effect=invoke) as request,
        patch.object(RuntimeSource, "schedule") as schedule,
    ):
        paths = await asyncio.gather(*(installer.ensure() for _ in range(5)))
        assert len(set(paths)) == 1
        executable = paths[0]
        assert executable.read_bytes() == b"self-contained fixture"
        assert (executable.parent / "zh-Hans/resources.dll").is_file()
        assert installer.current_path() == executable
        assert await DesktopRuntimeInstaller(tmp_path).ensure(local=True) == executable
        assert [call.args[0] for call in request.await_args_list] == ["verify", "ensure", "verify"]
        schedule.assert_called_once()
        progress.start.assert_awaited_once()
        progress.stop.assert_awaited_once()
        assert progress.start.call_args.args[0]["stage"] == "done"


@pytest.mark.anyio
@pytest.mark.parametrize(("field", "bad"), [
    ("component", "sky"), ("target", "darwin-arm64"), ("manifestSha256", "b" * 64),
    ("entry", "other.exe"), ("root", "relative"), ("version", ""),
])
async def test_wrong_receipt_never_selects_runtime(tmp_path: Path, receipt: bytes, field: str, bad: str) -> None:
    installer = DesktopRuntimeInstaller(tmp_path)
    with patch.object(RuntimeSource, "invoke", return_value=json.dumps({**json.loads(receipt), field: bad}).encode()) as invoke:
        with pytest.raises(ValueError):
            await installer.ensure()
        invoke.assert_awaited_once_with("verify")
    assert installer.selected is None and installer.current_path() is None


@pytest.mark.anyio
async def test_missing_dotnet_component_never_launched(tmp_path: Path, receipt: bytes) -> None:
    (Path(json.loads(receipt)["root"]) / "coreclr.dll").unlink()
    installer = DesktopRuntimeInstaller(tmp_path)
    with patch.object(RuntimeSource, "invoke", return_value=receipt), pytest.raises(ValueError, match="coreclr"):
        await installer.ensure()
    assert installer.selected is None


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["cancel", "timeout", "offline"])
async def test_failed_download_never_publishes_and_closes_progress(tmp_path: Path, mode: str) -> None:
    started = asyncio.Event()
    progress = AsyncMock()

    async def blocked(action, **kwargs):
        if action == "ensure" and mode != "offline":
            started.set()
            await asyncio.Event().wait()
        return None

    installer = DesktopRuntimeInstaller(tmp_path, progress=progress, timeout=0.1 if mode == "timeout" else 3)
    with patch.object(RuntimeSource, "invoke", side_effect=blocked):
        task = asyncio.create_task(installer.ensure())
        if mode == "cancel":
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
        with pytest.raises({"cancel": asyncio.CancelledError, "timeout": TimeoutError, "offline": ValueError}[mode]):
            await task
    assert installer.current_path() is None and installer.selected is None
    assert progress.start.await_args.args[0]["stage"] == ("cancelled" if mode == "cancel" else "failed")
    progress.stop.assert_awaited_once()


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/escape", "C:escape", "a\\..\\b", "a/../b",
                                  "a//b", "a/./b", "bad:stream", "NUL", "dir/COM1.txt", "trailing.", "space "])
def test_zip_path_escape_and_windows_ambiguity_rejected(tmp_path, name):
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr(name, "bad")
    with pytest.raises(AppError, match="unsafe"):
        Upgrade.safe_extract_zip(archive, tmp_path / "unpacked")
    assert not (tmp_path / "unpacked").exists()


@pytest.mark.parametrize("failure", ["symlink", "duplicate", "bytes", "files"])
def test_zip_link_duplicate_and_expansion_limits(tmp_path, failure):
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as output:
        if failure == "symlink":
            entry = zipfile.ZipInfo("link")
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            output.writestr(entry, "../outside")
        else:
            output.writestr("FILE", "12345")
            output.writestr("file" if failure == "duplicate" else "other", "12345")
    with pytest.raises(AppError):
        Upgrade.safe_extract_zip(archive, tmp_path / "unpacked", max_bytes=1 if failure == "bytes" else 100,
                                 max_files=1 if failure == "files" else 10)
    assert not (tmp_path / "unpacked").exists()
