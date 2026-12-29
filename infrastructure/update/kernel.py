# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""按 SDK 版本核验本地程序组，发行客户端委托受信安装器管理内核。"""

import asyncio
import os
import sys
from dataclasses import dataclass
from importlib.metadata import (
    PackageNotFoundError,
    version,
)
from pathlib import Path

from infrastructure.config.paths import ApplicationLayout
from infrastructure.config.runtime_paths import runtimes_dir
from infrastructure.errors import AppError
from infrastructure.platform.macos_security import macos_path_has_quarantine
from infrastructure.update.kernel_manifest import (
    kernel_programs,
    local_kernel_cache,
    parse_kernel_manifest,
    read_manifest,
    verify_local_group,
)
from infrastructure.update.zyra import (
    INSTALLER,
    Receipt,
    RuntimeSource,
    installer_available,
    installer_path,
    is_link_or_reparse_point,
    native_target,
    packaged_process,
)
from metadata import const


def _validate_kernel(receipt: Receipt) -> None:
    """安装器已校验所有文件的完整摘要，启动前再核对入口和同目录的助手集合。"""
    if receipt.node is not None or Path(receipt.entry).parent != Path(receipt.root):
        raise ValueError("Unexpected kernel receipt")
    _validate_executables(Path(receipt.entry), receipt.target)


def _validate_executables(entry: Path, target: str) -> None:
    """拒绝多余文件、链接、不可执行程序和隔离中的原生程序。"""
    root = entry.parent
    names = kernel_programs("win32" if target.startswith("win32-") else "darwin")
    if (
        entry != root / names[0] or is_link_or_reparse_point(root)
        or is_link_or_reparse_point(root.parent)
        or {file.name for file in root.iterdir()} != set(names)
    ):
        raise ValueError("Unexpected kernel executable group")
    for name in names:
        executable = root / name
        if not installer_available(executable):
            raise ValueError("Invalid kernel executable")
        if target.startswith("darwin-") and macos_path_has_quarantine(executable):
            raise ValueError("Quarantined kernel executable")


def _local_entry(directory: Path, sdk_version: str) -> Path:
    """核验构建时固定的本地程序组，全程不启动安装器。"""
    try:
        bundle = parse_kernel_manifest(read_manifest(directory))
        if bundle.version != sdk_version:
            raise ValueError("本地执行内核与 SDK 版本不一致")
        entry = verify_local_group(directory, sys.platform, bundle)
        _validate_executables(entry, native_target())
        return entry
    except (AppError, OSError) as error:
        raise ValueError(f"无法核验本地执行内核，请重新运行 python build.py。{error}") from error


@dataclass(frozen=True, slots=True)
class KernelResolver:
    """固定本次进程的内核来源，首次使用时校验本地文件或调用安装器。"""

    installer: Path
    packaged: bool
    local: Path | None = None

    async def __call__(self, sdk_version: str) -> Path:
        """只交付受当前 SDK 支持的入口，候选更新不改变已启动进程的路径。"""
        if self.packaged:
            try:
                installed = version("agent-runtime-sdk")
            except PackageNotFoundError as error:
                raise ValueError("缺少执行内核 SDK 版本信息") from error
            if installed != sdk_version:
                raise ValueError("执行内核 SDK 版本不一致")
        if self.local is not None:
            return await asyncio.to_thread(_local_entry, self.local, sdk_version)
        target = native_target()
        source = RuntimeSource(
            self.installer, "kernel", target, runtimes_dir() / "kernel" / target, expected_version=sdk_version,
        )
        try:
            async with asyncio.timeout(60):
                data = await source.invoke("verify")
            if data is None:
                async with asyncio.timeout(300):
                    receipt = await source.receipt("ensure")
            else:
                receipt = source.parse_receipt(data)
            await asyncio.to_thread(_validate_kernel, receipt)
        except (OSError, ValueError) as error:
            raise ValueError(f"无法安装或验证本地执行内核 {sdk_version}") from error
        if data is not None:
            source.schedule(receipt, _validate_kernel)
        return Path(receipt.entry)


def kernel_resolver(layout: ApplicationLayout | None) -> KernelResolver | None:
    """发行安装器优先且失败不降级，本地应用只读取自身资源目录。"""
    compiled = packaged_process()
    if compiled or (layout and layout.packaged):
        installer = installer_path(None) if compiled or layout is None else layout.root / INSTALLER
        local = installer.parent / const.SCHEMATIC / const.KERNEL
        if not installer.exists() and not installer.is_symlink() and (local / "manifest.json").exists():
            return KernelResolver(installer, True, local)
        return KernelResolver(installer, True)
    if os.environ.get("EIDOS_SERVER_BIN"):
        return None
    root = layout.root if layout else Path(__file__).resolve().parents[2]
    installer = installer_path(root)
    if os.environ.get("ZYRA_BIN") or installer.exists() or installer.is_symlink():
        return KernelResolver(installer, False)
    dist = root.parent / "Eidos" / "dist"
    manifest = dist / "manifest.json"
    local = dist if manifest.exists() or manifest.is_symlink() else local_kernel_cache(root, sys.platform)
    return KernelResolver(installer, False, local)


if __name__ == '__main__':
    pass
