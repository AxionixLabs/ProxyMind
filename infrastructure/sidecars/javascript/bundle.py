# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""从宿主指定的安装器取得 Sky 运行时，不从项目目录发现程序。"""

import asyncio
import contextlib
import hashlib
import json
import os
import platform
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from agent.ports.javascript import (
    JavaScriptExecutionError,
    JavaScriptFailureKind,
)
from agent.protocol.json_value import ThawedJsonValue

WORKER = "lib/node_modules/@eidos/repl/worker.js"
ENTRY = "lib/node_modules/@eidos/cua-repl/index.js"
NODE = "bin/node.exe" if sys.platform == "win32" else "bin/node"
INSTALLER = "zyra.exe" if sys.platform == "win32" else "zyra"
MAX_METADATA = 65536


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
        receipt = _document(data)
        digest = receipt.get("manifestSha256")
        directory = receipt.get("root")
        arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(
            platform.machine().lower()
        )
        if (
            receipt.get("component") != "sky"
            or not arch
            or receipt.get("target") != f"{sys.platform}-{arch}"
            or not isinstance(directory, str)
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
        ):
            raise ValueError("Invalid Sky receipt")
        root = Path(directory)
        node, worker = root / NODE, root / WORKER
        if (
            not root.is_absolute() or ".." in root.parts or root.name != digest
            or receipt.get("node") != str(node) or receipt.get("entry") != str(root / ENTRY)
            or root.is_symlink() or not node.is_file() or node.is_symlink()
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
            or manifest.get("version") != receipt.get("version")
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


def installer_path(application_root: Path) -> Path:
    """固定可信宿主指定的程序位置，不搜索系统 PATH。"""
    override = os.environ.get("ZYRA_BIN")
    return Path(override) if override else application_root / INSTALLER


def installer_available(installer: Path) -> bool:
    """检查宿主安装器是否为可执行的绝对路径，实际执行前仍需复核。"""
    if not installer.is_absolute() or ".." in installer.parts:
        return False
    if sys.platform == "win32" and installer.suffix.lower() != ".exe":
        return False
    try:
        info = installer.lstat()
        return (
            stat.S_ISREG(info.st_mode)
            and info.st_size > 0
            and os.access(installer, os.X_OK)
        )
    except (OSError, ValueError):
        return False


async def _invoke(installer: Path, action: str) -> bytes | None:
    """调用受信安装器，取消和超时均回收进程。"""
    process = await asyncio.create_subprocess_exec(
        str(installer), action, "sky", "--client", "mind",
        cwd=installer.parent,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(
            process.communicate(), timeout=30 if action == "verify" else 180,
        )
        return stdout if process.returncode == 0 else None
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()


async def resolve_bundle(installer: Path, *, install: bool) -> JavaScriptBundle:
    """优先离线复核，首次执行可由安装器按签名策略安装。"""
    if not installer_available(installer):
        raise _unavailable("Missing trusted Zyra installer. Configure an absolute ZYRA_BIN.")
    try:
        receipt = await _invoke(installer, "verify")
        if receipt is None and install:
            receipt = await _invoke(installer, "ensure")
        if receipt is None:
            raise _unavailable("Zyra could not verify Sky for this client.")
        return await asyncio.to_thread(JavaScriptBundle.from_receipt, receipt)
    except (ValueError, OSError, RecursionError) as exc:
        raise _unavailable("Unable to verify the Sky Node REPL runtime.") from exc


if __name__ == '__main__':
    pass
