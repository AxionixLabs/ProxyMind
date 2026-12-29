import hashlib
import io
import json
import plistlib
import struct
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest

from infrastructure.sidecars.assets import (
    MACOS_DESKTOP_EXECUTABLE,
    desktop_runtime_files,
)
from infrastructure.sidecars.desktop.install import DesktopRuntimeInstaller
from infrastructure.update.zyra import RuntimeSource
from tests.fixtures.entry_permissions import track_entry_permissions


@pytest.fixture(autouse=True)
def macos_entry_permissions(monkeypatch: pytest.MonkeyPatch) -> None:
    """为桌面组件入口保留 macOS 权限。"""
    track_entry_permissions(monkeypatch, Path(MACOS_DESKTOP_EXECUTABLE).name)


def macos_archive(*, cpu: int = 0x0100000C, minimum: int = 0x000E0200, identifier: str = "com.axionixlabs.desktop-sidecar") -> bytes:
    command = struct.pack("<6I", 0x32, 24, 1, minimum, 0x001A0000, 0)
    binary = struct.pack("<8I", 0xFEEDFACF, cpu, 0, 2, 1, len(command), 0, 0) + command
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr(MACOS_DESKTOP_EXECUTABLE, binary)
        archive.writestr("DesktopSidecar.app/Contents/Info.plist", plistlib.dumps({
            "CFBundleIdentifier": identifier, "CFBundleExecutable": "desktop-sidecar", "CFBundlePackageType": "APPL",
            "LSMinimumSystemVersion": "14.2", "LSUIElement": True,
        }))
        archive.writestr("DesktopSidecar.app/Contents/_CodeSignature/CodeResources", b"signature fixture")
    return output.getvalue()


def receipt_for(tmp_path: Path, body: bytes) -> bytes:
    digest = hashlib.sha256(body).hexdigest()
    root = tmp_path / digest
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        archive.extractall(root)
    entry = root / MACOS_DESKTOP_EXECUTABLE
    entry.chmod(0o755)
    return json.dumps({
        "component": "cua", "target": "darwin-arm64", "version": "0.1.0", "manifestSha256": digest,
        "root": str(root), "entry": str(entry),
    }).encode()


@pytest.mark.anyio
async def test_mac_install_revalidates_entry_permissions_and_signature(tmp_path: Path) -> None:
    receipt = receipt_for(tmp_path, macos_archive())
    with (
        patch.object(RuntimeSource, "invoke", side_effect=[None, receipt, receipt, receipt]),
        patch.object(RuntimeSource, "schedule"),
        patch("infrastructure.sidecars.desktop.install._verify_macos_signature") as verify,
    ):
        executable = await DesktopRuntimeInstaller(tmp_path, platform="darwin").ensure()
        assert executable == Path(json.loads(receipt)["entry"])
        assert executable.stat().st_mode & 0o777 == 0o755
        assert len(desktop_runtime_files(executable.parents[3], platform="darwin")) == 3
        assert await DesktopRuntimeInstaller(tmp_path, platform="darwin").ensure(local=True) == executable
        assert verify.call_count == 2
        executable.chmod(0o644)
        with pytest.raises(ValueError, match="permissions"):
            await DesktopRuntimeInstaller(tmp_path, platform="darwin").ensure(local=True)


@pytest.mark.anyio
@pytest.mark.parametrize("invalid", ["architecture", "deployment", "identity", "signature"])
async def test_mac_invalid_bundle_never_publishes(tmp_path: Path, invalid: str) -> None:
    body = macos_archive(cpu=0x01000007 if invalid == "architecture" else 0x0100000C,
                         minimum=0x000F0000 if invalid == "deployment" else 0x000E0200,
                         identifier="changed.identity" if invalid == "identity" else "com.axionixlabs.desktop-sidecar")
    with (
        patch.object(RuntimeSource, "invoke", return_value=receipt_for(tmp_path, body)) as invoke,
        patch("infrastructure.sidecars.desktop.install._verify_macos_signature",
              side_effect=ValueError("invalid signature") if invalid == "signature" else None),
    ):
        installer = DesktopRuntimeInstaller(tmp_path, platform="darwin")
        with pytest.raises(ValueError):
            await installer.ensure(refresh=True)
        assert installer.selected is None and installer.current_path() is None
        assert [call.args[0] for call in invoke.await_args_list] == ["prepare"]
