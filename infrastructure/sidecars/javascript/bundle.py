# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""从宿主指定的安装器取得 Sky 运行时，不从项目目录发现程序。"""

import asyncio
import hashlib
import json
import platform
import sys
from dataclasses import dataclass
from pathlib import Path

from agent.ports.javascript import (
    JavaScriptExecutionError,
    JavaScriptFailureKind,
)
from agent.protocol.json_value import ThawedJsonValue
from infrastructure.config.runtime_paths import runtimes_dir
from infrastructure.update.zyra import (
    MAX_METADATA,
    Receipt,
    RuntimeSource,
    installer_available,
)

WORKER = "lib/node_modules/@eidos/repl/worker.js"
ENTRY = "lib/node_modules/@eidos/cua-repl/index.js"
NODE = "bin/node.exe" if sys.platform == "win32" else "bin/node"


def _unavailable(reason: str) -> JavaScriptExecutionError:
    """返回不会泄露安装器诊断和本地路径的启动错误。"""
    return JavaScriptExecutionError(JavaScriptFailureKind.UNAVAILABLE, reason)


def _document(data: bytes) -> dict[str, ThawedJsonValue]:
    """读取长度受限的发行清单或安装回执。"""
    if len(data) > MAX_METADATA:
        raise ValueError("Oversized runtime metadata")
    value: ThawedJsonValue = json.loads(data)
    if not isinstance(value, dict):
        raise ValueError("Invalid runtime metadata")
    return value


@dataclass(frozen=True, slots=True)
class JavaScriptBundle:
    """绑定同一已校验发行目录的 Node 与私有工作进程。"""

    node: Path
    worker: Path

    @classmethod
    def from_receipt(cls, data: bytes) -> "JavaScriptBundle":
        """只接收本机 Sky 回执，并核对私有工作进程协议和入口。"""
        return cls.from_verified(Receipt.parse(data, "sky", _target()))

    @classmethod
    def from_verified(cls, receipt: Receipt) -> "JavaScriptBundle":
        """在版本切换前核验本机工作进程协议和绑定的文件。"""
        digest = receipt.manifestSha256
        root = Path(receipt.root)
        node, worker = root / NODE, root / WORKER
        if (
            receipt.node != str(node) or receipt.entry != str(root / ENTRY)
            or not node.is_file() or node.is_symlink()
            or not worker.is_file() or worker.is_symlink()
        ):
            raise ValueError("Invalid Sky runtime paths")
        with (root / "manifest.json").open("rb") as stream:
            raw = stream.read(MAX_METADATA + 1)
        manifest = _document(raw)
        api = manifest.get("node_repl")
        files = manifest.get("files")
        if (
            hashlib.sha256(raw).hexdigest() != digest
            or manifest.get("version") != receipt.version
            or not isinstance(manifest.get("version"), str)
            or manifest.get("node_path") != NODE
            or manifest.get("mcp_entry") != ENTRY
            or not isinstance(api, dict) or type(api.get("protocol")) is not int
            or api.get("protocol") != 1 or api.get("worker") != WORKER
            or not isinstance(files, dict) or NODE not in files
        ):
            raise ValueError("Expected Sky Node REPL protocol 1")
        with worker.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != files.get(WORKER):
                raise ValueError("Invalid Sky worker digest")
        return cls(node, worker)


def _target() -> str:
    """按本机架构选择发行目标。"""
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(
        platform.machine().lower()
    )
    if not arch:
        raise ValueError("Invalid Sky target")
    return f"{sys.platform}-{arch}"


def _validate_worker(receipt: Receipt) -> None:
    """后台候选版本必须满足与冷启动相同的协议和文件校验。"""
    JavaScriptBundle.from_verified(receipt)


async def resolve_bundle(installer: Path, *, install: bool) -> JavaScriptBundle:
    """探测只做离线核验，启动工作进程时由安装器检查更新并处理断网。"""
    if not installer_available(installer):
        raise _unavailable("Missing trusted Zyra installer. Configure an absolute ZYRA_BIN.")
    try:
        target = _target()
        source = RuntimeSource(installer, "sky", target, runtimes_dir() / "sky" / target)
        async with asyncio.timeout(30):
            data = await source.invoke("verify")
        if data is None:
            if not install:
                raise _unavailable("Zyra could not verify Sky for this client.")
            async with asyncio.timeout(180):
                receipt = await source.receipt("ensure")
        else:
            receipt = Receipt.parse(data, "sky", target)
        bundle = await asyncio.to_thread(JavaScriptBundle.from_verified, receipt)
        if install and data is not None:
            source.schedule(receipt, _validate_worker)
        return bundle
    except (ValueError, OSError, RecursionError) as exc:
        raise _unavailable("Unable to verify the Sky Node REPL runtime.") from exc


if __name__ == '__main__':
    pass
