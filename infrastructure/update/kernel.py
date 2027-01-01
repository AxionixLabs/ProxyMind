# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""按发行清单版本核验本地程序组，发行客户端委托受信安装器管理内核。"""

import asyncio
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from agent.protocol.failures import KernelUnavailableError
from infrastructure.config.paths import ApplicationLayout
from infrastructure.config.runtime_paths import runtimes_dir
from infrastructure.errors import AppError
from infrastructure.platform.macos_security import macos_path_has_quarantine
from infrastructure.update.kernel_manifest import (
    MissingKernelManifest,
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
from observability import observe_exception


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


def _local_entry(directory: Path, kernel_version: str) -> Path:
    """核验构建时固定的本地程序组，全程不启动安装器。"""
    try:
        bundle = parse_kernel_manifest(read_manifest(directory))
        if bundle.version != kernel_version:
            raise KernelUnavailableError("本地执行内核与发行清单版本不一致，请重新运行 python build.py。")
        entry = verify_local_group(directory, sys.platform, bundle)
        _validate_executables(entry, native_target())
        return entry
    except KernelUnavailableError:
        raise
    except (AppError, OSError, ValueError) as error:
        observe_exception("kernel.local.verification_failed", error, directory=str(directory))
        if isinstance(error, MissingKernelManifest):
            raise KernelUnavailableError("缺少运行时清单，请运行 python build.py。") from error
        raise KernelUnavailableError("运行时文件校验失败，请重新运行 python build.py。") from error


@dataclass(frozen=True, slots=True)
class KernelResolver:
    """固定本次进程的内核来源，首次使用时校验本地文件或调用安装器。"""

    installer: Path
    local: Path | None = None

    async def __call__(self, kernel_version: str) -> Path:
        """只交付受当前发行清单支持的入口，候选更新不改变已启动进程的路径。"""
        if self.local is not None:
            return await asyncio.to_thread(_local_entry, self.local, kernel_version)
        target = native_target()
        source = RuntimeSource(
            self.installer, "kernel", target, runtimes_dir() / "kernel" / target, expected_version=kernel_version,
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
            observe_exception("kernel.install.failed", error, version=kernel_version, include_message=False)
            raise KernelUnavailableError(f"无法安装或验证本地执行内核 {kernel_version}") from error
        if data is not None:
            source.schedule(receipt, _validate_kernel)
        return Path(receipt.entry)


def kernel_resolver(layout: ApplicationLayout | None) -> KernelResolver | None:
    """发行包固定使用随包安装器，仅源码运行可以选择本地程序组。"""
    compiled = packaged_process()
    if compiled or (layout and layout.packaged):
        installer = installer_path(None) if compiled or layout is None else layout.root / INSTALLER
        return KernelResolver(installer)
    if os.environ.get("EIDOS_SERVER_BIN"):
        return None
    root = layout.root if layout else Path(__file__).resolve().parents[2]
    installer = installer_path(root)
    if os.environ.get("ZYRA_BIN") or installer.exists() or installer.is_symlink():
        return KernelResolver(installer)
    dist = root.parent / "Eidos" / "dist"
    manifest = dist / "manifest.json"
    local = dist if manifest.exists() or manifest.is_symlink() else local_kernel_cache(root, sys.platform)
    return KernelResolver(installer, local)


if __name__ == '__main__':
    pass
