# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""按本次使用的安装器回执加入工具目录，不从工作区或预览记录发现二进制。"""

import asyncio
import os
from pathlib import Path

from infrastructure.config.paths import ApplicationLayout
from infrastructure.config.runtime_paths import runtimes_dir
from infrastructure.platform.macos_security import macos_path_has_quarantine
from infrastructure.update.zyra import (
    Receipt,
    RuntimeSource,
    installer_available,
    installer_path,
    is_link_or_reparse_point,
)
from observability import observe


_TARGETS = {"win32": "win32-x64", "darwin": "darwin-arm64"}
_PREPARE_TIMEOUT = 8.0


def _validate_rg(receipt: Receipt) -> None:
    """只把包含唯一受信可执行文件的版本目录加入命令路径。"""
    directory = Path(receipt.root)
    entry = directory / ("rg.exe" if receipt.target == "win32-x64" else "rg")
    if (
        os.pathsep in str(directory) or receipt.entry != str(entry)
        or is_link_or_reparse_point(directory) or list(directory.iterdir()) != [entry]
        or is_link_or_reparse_point(entry)
        or not entry.is_file() or not entry.stat().st_size or not os.access(entry, os.X_OK)
    ):
        raise ValueError("Unexpected ripgrep executable or directory")
    if receipt.target == "darwin-arm64" and macos_path_has_quarantine(entry):
        raise ValueError("Quarantined executable")


async def route_shell_tools(layout: ApplicationLayout) -> None:
    """只为搜索工具离线核验或首次安装，缺少发行源或超时时保留系统命令。"""
    installer = installer_path(layout.root)
    target = _TARGETS.get(layout.platform)
    if not target or not installer_available(installer):
        return
    source = RuntimeSource(installer, "rg", target, runtimes_dir() / "rg" / target)
    try:
        async with asyncio.timeout(_PREPARE_TIMEOUT):
            data = await source.invoke("verify")
            if data is None:
                receipt = await source.receipt("ensure")
            else:
                receipt = Receipt.parse(data, "rg", target)
            await asyncio.to_thread(_validate_rg, receipt)
            prepend_path(Path(receipt.root))
            if data is not None:
                source.schedule(receipt, _validate_rg)
    except (OSError, ValueError) as error:
        observe("runtime.tools.unavailable", component="rg", reason=type(error).__name__)


def prepend_path(folder: Path) -> None:
    """把目录加入 PATH 开头，已存在时不重复加入。"""
    text = str(folder)
    current = os.environ.get("PATH", "")
    parts = [item for item in current.split(os.pathsep) if item]
    if text not in parts:
        os.environ["PATH"] = text + (os.pathsep + current if current else "")


if __name__ == '__main__':
    pass
