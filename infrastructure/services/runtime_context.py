# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import sys
from dataclasses import dataclass

from infrastructure.errors import AppError
from infrastructure.update.assets import ToolServiceInstaller


@dataclass(frozen=True, slots=True)
class ServiceRuntimeSpec:
    """持有会话使用的安装器，启动时读取该实例已验证的版本入口。"""

    installer: ToolServiceInstaller
    level: str
    packaged: bool
    working_directory: str | None = None

    @property
    def executable(self) -> str | None:
        """只读查询候选入口，未安装时不构造虚假路径。"""
        path = self.installer.current_path()
        return str(path) if path else None

    @property
    def launch_command(self) -> list[str]:
        """在准备完成后按会话固定的版本生成命令。"""
        if not self.packaged:
            return [sys.executable, "-m", "sidecars.helix.service", "--level", self.level]
        entry = self.installer.selected
        if entry is None:
            raise AppError("Tool service runtime has not been verified")
        return [str(entry), "--level", self.level]

    @property
    def path_entries(self) -> tuple[str, ...]:
        """仅将已验证的服务入口目录加入环境。"""
        entry = self.installer.selected
        return (str(entry.parent),) if entry else ()


@dataclass(frozen=True, slots=True)
class ServiceRuntimeContext:
    """描述服务运行时在当前入口下的准备参数。"""

    spec: ServiceRuntimeSpec
    platform: str
    packaged: bool
    env_symbol: str
    app_desc: str


if __name__ == '__main__':
    pass
