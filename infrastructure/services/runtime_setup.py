# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import os
import stat
from pathlib import Path

from infrastructure.errors import AppError
from infrastructure.services.server_manager import ServerManage
from infrastructure.update.assets import ToolServiceInstaller
from .runtime_context import (
    ServiceRuntimeContext,
    ServiceRuntimeSpec,
)


def runtime_status(server_manager: ServerManage | None) -> str:
    """返回本地服务管理器的可读状态。"""
    if server_manager is None:
        return "unbound"
    return f"bound port={server_manager.port}"


def resolve_service_runtime(
    *,
    platform: str,
    cache_root: Path,
    level: str,
    packaged: bool,
    application_root: str | None = None,
) -> ServiceRuntimeSpec:
    """根据平台和运行形态解析本地服务运行时。"""
    if platform not in {"win32", "darwin"}:
        raise AppError(f"unsupported platform: {platform}")

    return ServiceRuntimeSpec(
        installer=ToolServiceInstaller(
            cache_root / "tool-service", platform=platform,
            application_root=Path(application_root) if application_root else None,
        ),
        level=level,
        packaged=packaged,
        working_directory=(None if packaged else application_root),
    )


def prepend_runtime_paths(
    spec: ServiceRuntimeSpec,
    *,
    env_symbol: str,
) -> None:
    """把运行时依赖目录加入 PATH。"""
    current = os.environ.get("PATH", "")

    existing = {
        os.path.normcase(os.path.normpath(item))
        for item in current.split(env_symbol)
        if item
    }

    missing = [
        entry
        for entry in spec.path_entries
        if os.path.normcase(os.path.normpath(entry)) not in existing
    ]

    if not missing:
        return None

    os.environ["PATH"] = env_symbol.join(
        [*missing, current]
        if current
        else missing
    )


def verify_runtime_paths(
    spec: ServiceRuntimeSpec,
    *,
    packaged: bool,
    app_desc: str,
) -> None:
    """检查打包形态下的运行时文件是否可被发现。"""
    if not packaged:
        return None

    entry = spec.installer.selected
    if entry is None or not entry.is_file():
        raise AppError(f"{app_desc} missing tool service runtime")


async def authorize_runtime_files(
    spec: ServiceRuntimeSpec,
    *,
    platform: str,
) -> None:
    """只验证已发布入口权限，不修改已固定的版本目录。"""
    if platform != "darwin":
        return None

    entry = spec.installer.selected
    if entry is not None and not entry.stat().st_mode & stat.S_IXUSR:
        raise AppError("Tool service executable is not executable")


def service_runtime_asset_missing(context: ServiceRuntimeContext) -> bool:
    """判断服务运行时资产是否缺失。"""
    return context.packaged and context.spec.executable is None


async def ensure_runtime_started(server_manager: ServerManage | None) -> None:
    """确认本地服务已经启动并可用。"""
    if server_manager is None:
        raise AppError("Runtime manager is not bound")
    await server_manager.ensure_running()


if __name__ == '__main__':
    pass
