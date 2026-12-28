# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import subprocess
from pathlib import Path

from infrastructure.sidecars.assets import (
    MACOS_DESKTOP_EXECUTABLE,
    desktop_runtime_files,
)
from infrastructure.update.installer import RuntimeInstaller
from infrastructure.update.runtime import Upgrade


class DesktopRuntimeInstaller(RuntimeInstaller):
    """校验桌面组件的自包含目录与平台签名。"""

    service = "cua"
    label = "CUA"
    event_prefix = "desktop.runtime"
    max_download = 256 * 1024**2
    request_timeout = 30.0

    @property
    def entry(self) -> Path:
        """返回桌面进程入口。"""
        return Path(MACOS_DESKTOP_EXECUTABLE if self._platform == "darwin" else "desktop-sidecar.exe")

    def _extract(self, archive: Path, runtime: Path) -> None:
        """只给固定的 macOS 入口恢复执行权限。"""
        Upgrade.safe_extract_zip(archive, runtime, max_bytes=512 * 1024**2, max_files=5000)
        if self._platform == "darwin":
            (runtime / self.entry).chmod(0o755)

    def _files(self, directory: Path) -> tuple[Path, ...]:
        """复核桌面组件布局和签名。"""
        files = desktop_runtime_files(directory, platform=self._platform)
        if self._platform == "darwin":
            _verify_macos_signature(directory)
        return tuple(files)


def _verify_macos_signature(runtime: Path) -> None:
    """发布与缓存复用前校验 bundle 完整签名，不修改隔离属性或绕过 Gatekeeper。"""
    try:
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(runtime / "DesktopSidecar.app")],
                       check=True, capture_output=True, timeout=15)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ValueError("CUA macOS bundle signature verification failed") from error


if __name__ == '__main__':
    pass
