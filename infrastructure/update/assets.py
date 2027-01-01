# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import re
import stat
from pathlib import Path

from agent.protocol.failures import failure_message
from infrastructure.errors import AppError
from infrastructure.update.installer import RuntimeInstaller
from infrastructure.update.runtime import UpgradeProgress
from metadata import const


class ToolServiceInstaller(RuntimeInstaller):
    """通过共享版本缓存安装可选工具服务，不写入客户端应用目录。"""

    service = const.TOOL_SERVICE_COMPONENT
    label = "Tool Service"
    event_prefix = "tool_service.runtime"

    @property
    def entry(self) -> Path:
        """返回发布包中固定的可执行文件路径。"""
        if self._platform == "darwin":
            return Path(f"{self.service}.app", "Contents", "MacOS", self.service)
        return Path(f"{self.service}.dist", f"{self.service}.exe")

    def validate_files(self, directory: Path, version: str) -> None:
        """限制到支持本机授权交接的正式版本，完整目录由安装器验证。"""
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or tuple(map(int, version.split("."))) < (0, 2, 0):
            raise ValueError("Tool service requires version 0.2.0 or newer")
        entry = directory / self.entry
        if not entry.is_file() or (self._platform == "darwin" and not entry.stat().st_mode & stat.S_IXUSR):
            raise ValueError("Tool service executable missing or not executable")

    async def prepare(self, *, explicit_upgrade: bool, progress: UpgradeProgress | None) -> bool:
        """正常启动时校验本地版本，首次安装和主动升级才请求清单。"""
        local = not explicit_upgrade and self.current_path() is not None
        try:
            await self.ensure(local=local, refresh=explicit_upgrade, progress=None if local else progress)
        except (OSError, ValueError) as error:
            raise AppError(failure_message(error, "Could not install the local tool service.")) from error
        return not local


if __name__ == '__main__':
    pass
