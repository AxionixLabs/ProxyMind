# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""按客户端 SDK 版本定位本机执行内核，安装和切换由宿主安装器负责。"""

import asyncio
import os
from dataclasses import dataclass
from importlib.metadata import (
    PackageNotFoundError,
    version,
)
from pathlib import Path

from infrastructure.config.paths import ApplicationLayout
from infrastructure.config.runtime_paths import runtimes_dir
from infrastructure.platform.macos_security import macos_path_has_quarantine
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


def _validate_kernel(receipt: Receipt) -> None:
    """安装器已校验所有文件的完整摘要，启动前再核对入口和同目录的助手集合。"""
    root = Path(receipt.root)
    names: tuple[str, ...] = ("eidos-server", "agent-runtime-exec-server", "agent-runtime-code-mode-host")
    if receipt.target.startswith("win32-"):
        names = tuple(f"{name}.exe" for name in (*names, "agent-command-runner", "agent-windows-sandbox-setup"))
    if (
        receipt.entry != str(root / names[0]) or receipt.node is not None
        or is_link_or_reparse_point(root.parent)
        or {file.name for file in root.iterdir()} != set(names)
    ):
        raise ValueError("Unexpected kernel executable group")
    for name in names:
        executable = root / name
        if not installer_available(executable):
            raise ValueError("Invalid kernel executable")
        if receipt.target.startswith("darwin-") and macos_path_has_quarantine(executable):
            raise ValueError("Quarantined kernel executable")


@dataclass(frozen=True, slots=True)
class KernelResolver:
    """绑定受信安装器，实际使用内核时才进行离线校验或首次下载。"""

    installer: Path
    packaged: bool

    async def __call__(self, sdk_version: str) -> Path:
        """只交付受当前 SDK 支持的入口，候选更新不改变已启动进程的路径。"""
        if self.packaged:
            try:
                installed = version("agent-runtime-sdk")
            except PackageNotFoundError as error:
                raise ValueError("缺少执行内核 SDK 版本信息") from error
            if installed != sdk_version:
                raise ValueError("执行内核 SDK 版本不一致")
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
    """仅源码启动可直接指定开发内核，独立应用固定使用可执行文件旁的安装器。"""
    if packaged_process():
        return KernelResolver(installer_path(None), True)
    if layout and layout.packaged:
        return KernelResolver(layout.root / INSTALLER, True)
    if os.environ.get("EIDOS_SERVER_BIN"):
        return None
    return KernelResolver(installer_path(layout.root if layout else None), False)


if __name__ == '__main__':
    pass
