# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import stat
import zipfile
from pathlib import Path

from infrastructure.errors import AppError
from infrastructure.update.installer import RuntimeInstaller
from infrastructure.update.runtime import (
    Upgrade,
    UpgradeProgress,
)
from metadata import const


class ToolServiceInstaller(RuntimeInstaller):
    """通过共享版本缓存安装可选工具服务，不写入客户端应用目录。"""

    service = const.TOOL_SERVICE_COMPONENT
    label = "Tool Service"
    event_prefix = "tool_service.runtime"
    max_download = 2 * 1024**3
    request_timeout = 120.0

    @property
    def entry(self) -> Path:
        """返回发布包中固定的可执行文件路径。"""
        if self._platform == "darwin":
            return Path(f"{self.service}.app", "Contents", "MacOS", self.service)
        return Path(f"{self.service}.dist", f"{self.service}.exe")

    def _extract(self, archive: Path, runtime: Path) -> None:
        """在同卷暂存区解压服务包，只发布服务目录。"""
        extracted = runtime.parent / "unpacked"
        Upgrade.safe_extract_zip(archive, extracted)
        bundle = self.entry.parts[0]
        source = extracted / bundle
        if not source.is_dir():
            children = list(extracted.iterdir())
            if len(children) != 1 or not (children[0] / bundle).is_dir():
                raise ValueError("Invalid tool service archive layout")
            source = children[0] / bundle
        runtime.mkdir()
        source.rename(runtime / bundle)
        if self._platform == "darwin":
            (runtime / self.entry).chmod(0o755)

    def _files(self, directory: Path) -> tuple[Path, ...]:
        """验证固定入口及完整文件集合，拒绝指向目录外的链接。"""
        entry = directory / self.entry
        if not entry.is_file() or (self._platform == "darwin" and not entry.stat().st_mode & stat.S_IXUSR):
            raise ValueError("Tool service executable missing or not executable")
        files: list[Path] = []
        for path in directory.rglob("*"):
            if path.is_symlink() or not path.resolve().is_relative_to(directory):
                raise ValueError("Unexpected link in tool service cache")
            if path.is_file() and path != directory / ".installed.json":
                files.append(path)
        return tuple(files)

    async def prepare(self, *, explicit_upgrade: bool, progress: UpgradeProgress | None) -> bool:
        """正常启动时校验本地版本，首次安装和主动升级才请求清单。"""
        local = not explicit_upgrade and self.current_path() is not None
        try:
            await self.ensure(local=local, refresh=explicit_upgrade, progress=None if local else progress)
        except (OSError, ValueError, zipfile.BadZipFile) as error:
            raise AppError(f"Tool service installation failed: {error}") from error
        return not local


if __name__ == '__main__':
    pass
