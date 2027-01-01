# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""从宿主指定的安装器取得 Sky 运行时，不从项目目录发现程序。"""

import asyncio
import os
import sys
import typing
from dataclasses import dataclass
from pathlib import Path

from agent.protocol.json_value import ThawedJsonValue
from infrastructure.config.runtime_paths import runtimes_dir
from infrastructure.errors import AppError
from infrastructure.sidecars.desktop.install import DesktopRuntimeInstaller
from infrastructure.update.sky_manifest import (
    ENTRY,
    NODE,
    MissingStandaloneMcp,
    verify_sky_manifest,
)
from infrastructure.update.zyra import (
    Receipt,
    RuntimeSource,
    installer_available,
    installer_path,
    native_target,
)


@dataclass(frozen=True, slots=True)
class SkyBundle:
    """绑定同一已校验发行目录的 Node 与私有MCP 入口。"""

    node: Path
    entry: Path
    isolated_browser: bool
    primary_desktop: bool

    @classmethod
    def from_verified(cls, receipt: Receipt) -> "SkyBundle":
        """在版本切换前核验本机 MCP 入口协议和绑定的文件。"""
        root = Path(receipt.root)
        node, entry = root / NODE, root / ENTRY
        if (
            # Windows 安装根目录可能含正斜杠。只统一分隔符，保留大小写与路径段校验。
            not receipt.node or receipt.node.replace("/", os.sep) != str(node)
            or receipt.entry.replace("/", os.sep) != str(entry)
            or not os.access(node, os.X_OK)
        ):
            raise ValueError("Invalid Sky runtime paths")
        manifest = verify_sky_manifest(root, receipt.target, receipt=receipt)
        return cls(node, entry, manifest.isolated_browser, manifest.primary_desktop)


def _validate_server(receipt: Receipt) -> None:
    """后台候选版本必须满足与冷启动相同的协议和文件校验。"""
    SkyBundle.from_verified(receipt)


async def resolve_bundle(installer: Path, *, install: bool) -> SkyBundle:
    """探测只做离线核验，启动 MCP 入口时由安装器检查更新并处理断网。"""
    if not installer_available(installer):
        raise RuntimeError("Missing trusted Zyra installer. Configure an absolute ZYRA_BIN.")
    try:
        target = native_target()
        source = RuntimeSource(installer, "sky", target, runtimes_dir() / "sky" / target)
        async with asyncio.timeout(30):
            data = await source.invoke("verify")
        if data is None:
            if not install:
                raise RuntimeError("Zyra could not verify Sky for this client.")
            async with asyncio.timeout(180):
                receipt = await source.receipt("ensure")
        else:
            receipt = source.parse_receipt(data)
        try:
            bundle = await asyncio.to_thread(SkyBundle.from_verified, receipt)
        except MissingStandaloneMcp:
            # verify 和 ensure 都可能返回已验签的旧包。只在替代版本通过宿主授权核验后切换。
            if not install:
                raise
            async with asyncio.timeout(180):
                updated = await source.upgrade(_validate_server)
            return await asyncio.to_thread(SkyBundle.from_verified, updated)
        if install and data is not None:
            source.schedule(receipt, _validate_server)
        return bundle
    except (AppError, ValueError, OSError, RecursionError) as exc:
        raise RuntimeError("Unable to verify the Sky Node REPL runtime.") from exc


class SkyRuntime:
    """只向内核提供已核验的启动声明，不持有工具、进程或调用会话。"""

    def __init__(self, root: Path) -> None:
        """固定安装器来源，按需准备可选桌面组件。"""
        self.root = root
        self.installer = installer_path(root)
        self.bundle: SkyBundle | None = None
        self.driver: DesktopRuntimeInstaller | None = None
        self.desktop_ready = False

    async def server(
        self, *, enabled: bool, computer: bool,
        on_warning: typing.Callable[[str], None] | None = None,
    ) -> dict[str, ThawedJsonValue] | None:
        """脚本关闭时完全跳过探测。桌面能力由独立开关和受信发行路径共同决定。"""
        self.desktop_ready = False
        if not enabled or not installer_available(self.installer):
            return None
        if self.bundle is None:
            self.bundle = await resolve_bundle(self.installer, install=True)
        env: dict[str, ThawedJsonValue] = {}
        surfaces: list[str] = []
        native = computer and sys.platform in {"win32", "darwin"}
        if native and not self.bundle.primary_desktop and on_warning:
            on_warning("Update the Sky runtime to enable primary display control.")
        if native and self.bundle.primary_desktop:
            try:
                if self.driver is None:
                    self.driver = DesktopRuntimeInstaller(
                        runtimes_dir() / "cua", platform=sys.platform, application_root=self.root,
                    )
                path = await self.driver.ensure(local=self.driver.current_path() is not None)
                if not path.is_absolute():
                    raise ValueError("Expected absolute Sky driver path")
            except (AppError, OSError, ValueError):
                if on_warning:
                    on_warning("Could not install or verify the desktop driver. Native app controls are unavailable this turn.")
            else:
                env["SKY_DESKTOP_DRIVER"] = str(path)
                env["SKY_COMPUTER_SCOPE"] = "desktop"
                surfaces.append("computer")
        if computer and self.bundle.isolated_browser:
            env["SKY_BROWSER_LAUNCH"] = "isolated"
            surfaces.append("browser")
        if surfaces:
            env["SKY_SURFACES"] = ",".join(surfaces)
            self.desktop_ready = True
        return {
            "command": str(self.bundle.node), "args": [str(self.bundle.entry), "--stdio"],
            "env": env, "enabled_tools": ["js", "js_reset"], "tool_timeout_sec": 600,
            # 内置连接由宿主按实际动作核验，不额外询问外层工具，重置只撤权。
            "tools": {"js": {"approval_mode": "approve"}, "js_reset": {"approval_mode": "approve"}},
        }


if __name__ == '__main__':
    pass
