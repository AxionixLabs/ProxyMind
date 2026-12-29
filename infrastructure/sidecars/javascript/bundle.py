# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""从宿主指定的安装器取得 Sky 运行时，不从项目目录发现程序。"""

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

from agent.ports.javascript import (
    JavaScriptExecutionError,
    JavaScriptFailureKind,
)
from infrastructure.config.runtime_paths import runtimes_dir
from infrastructure.update.sky_manifest import (
    ENTRY,
    NODE,
    WORKER,
    verify_sky_manifest,
)
from infrastructure.update.zyra import (
    Receipt,
    RuntimeSource,
    installer_available,
    native_target,
)


def _unavailable(reason: str) -> JavaScriptExecutionError:
    """返回不会泄露安装器诊断和本地路径的启动错误。"""
    return JavaScriptExecutionError(JavaScriptFailureKind.UNAVAILABLE, reason)


@dataclass(frozen=True, slots=True)
class JavaScriptBundle:
    """绑定同一已校验发行目录的 Node 与私有工作进程。"""

    node: Path
    worker: Path

    @classmethod
    def from_receipt(cls, data: bytes) -> "JavaScriptBundle":
        """只接收本机 Sky 回执，并核对私有工作进程协议和入口。"""
        return cls.from_verified(Receipt.parse(data, "sky", native_target()))

    @classmethod
    def from_verified(cls, receipt: Receipt) -> "JavaScriptBundle":
        """在版本切换前核验本机工作进程协议和绑定的文件。"""
        root = Path(receipt.root)
        node, worker, entry = root / NODE, root / WORKER, root / ENTRY
        if (
            receipt.node != str(node) or receipt.entry != str(entry)
            or not os.access(node, os.X_OK)
        ):
            raise ValueError("Invalid Sky runtime paths")
        manifest = verify_sky_manifest(root, receipt.target)
        if manifest.version != receipt.version or manifest.sha256 != receipt.manifestSha256:
            raise ValueError("Sky manifest does not match the installation receipt")
        return cls(node, worker)


def _validate_worker(receipt: Receipt) -> None:
    """后台候选版本必须满足与冷启动相同的协议和文件校验。"""
    JavaScriptBundle.from_verified(receipt)


async def resolve_bundle(installer: Path, *, install: bool) -> JavaScriptBundle:
    """探测只做离线核验，启动工作进程时由安装器检查更新并处理断网。"""
    if not installer_available(installer):
        raise _unavailable("Missing trusted Zyra installer. Configure an absolute ZYRA_BIN.")
    try:
        target = native_target()
        source = RuntimeSource(installer, "sky", target, runtimes_dir() / "sky" / target)
        async with asyncio.timeout(30):
            data = await source.invoke("verify")
        if data is None:
            if not install:
                raise _unavailable("Zyra could not verify Sky for this client.")
            async with asyncio.timeout(180):
                receipt = await source.receipt("ensure")
        else:
            receipt = source.parse_receipt(data)
        bundle = await asyncio.to_thread(JavaScriptBundle.from_verified, receipt)
        if install and data is not None:
            source.schedule(receipt, _validate_worker)
        return bundle
    except (ValueError, OSError, RecursionError) as exc:
        raise _unavailable("Unable to verify the Sky Node REPL runtime.") from exc


if __name__ == '__main__':
    pass
