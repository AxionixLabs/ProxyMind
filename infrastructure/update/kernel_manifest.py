# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""构建和本地启动共用的内核交付清单与固定平台文件组。"""

import hashlib
import json
import re
import typing
from pathlib import Path

from infrastructure.errors import AppError


class KernelFile(typing.NamedTuple):
    size: int
    sha256: str


class KernelManifest(typing.NamedTuple):
    version: str
    files: dict[str, KernelFile]
    revision: str

    @property
    def wheel(self) -> str:
        """仅选择与本次交付内核同版本的 SDK。"""
        return f"agent_runtime_sdk-{self.version}-py3-none-any.whl"


def kernel_platform(ops: str) -> str:
    """将宿主系统映射到内核交付目录。"""
    platform = {"darwin": "macos-arm64", "win32": "win-x64"}.get(ops)
    if platform is None:
        raise AppError("Unsupported distribution platform")
    return platform


def local_kernel_cache(root: Path, ops: str) -> Path:
    """在源码根下按平台隔离本地构建产物。"""
    return root / ".cache" / "local-kernel" / ops


def kernel_programs(ops: str) -> tuple[str, ...]:
    """顺序与安装器原生组的清单摘要一致。"""
    shared = ("eidos-server", "agent-runtime-exec-server", "agent-runtime-code-mode-host")
    if ops == "darwin":
        return shared
    if ops == "win32":
        return tuple(
            name + ".exe" for name in (*shared, "agent-command-runner", "agent-windows-sandbox-setup")
        )
    raise AppError("Unsupported distribution platform")


def parse_kernel_manifest(manifest: bytes) -> KernelManifest:
    """校验交付清单，提交号用于追溯，版本用于选择配套 SDK。"""
    try:
        index = json.loads(manifest)
    except (ValueError, UnicodeError) as error:
        raise AppError("Invalid runtime manifest") from error
    if not isinstance(index, dict) or not isinstance(index.get("files"), dict):
        raise AppError("Invalid runtime manifest")
    if type(index.get("protocolVersion")) is not int or index["protocolVersion"] != 1:
        raise AppError("Unsupported runtime protocol")
    version = index.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise AppError("Invalid runtime version")
    revision = index.get("revision")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise AppError("Invalid runtime revision")
    files = {}
    for name, spec in index["files"].items():
        if not isinstance(spec, dict):
            raise AppError(f"Invalid runtime manifest entry {name}")
        size, digest = spec.get("bytes"), spec.get("sha256")
        if type(size) is not int or size <= 0 or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise AppError(f"Invalid runtime manifest entry {name}")
        files[name] = KernelFile(size, digest)
    bundle = KernelManifest(version, files, revision)
    if "sdk/" + bundle.wheel not in files:
        raise AppError(f"Missing agent-runtime-sdk wheel for {version}")
    return bundle


def verify_kernel_files(bundle: KernelManifest, directory: Path, assets: dict[str, str]) -> None:
    """按交付清单核对实际将使用的文件。"""
    for name, destination in assets.items():
        entry = directory / destination
        spec = bundle.files.get(name)
        if spec is None or not entry.is_file() or entry.is_symlink() or entry.parent.is_symlink():
            raise AppError(f"Invalid local runtime asset {name}")
        with entry.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if entry.stat().st_size != spec.size or digest != spec.sha256:
            raise AppError(f"Runtime integrity check failed for {name}")


def read_manifest(directory: Path) -> bytes:
    """只从预期的交付目录读取有限大小的普通清单。"""
    path = directory / "manifest.json"
    if directory.parent.is_symlink() or directory.is_symlink() or path.is_symlink() or not path.is_file():
        raise AppError(f"Invalid runtime manifest: {path}")
    with path.open("rb") as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise AppError(f"Oversized runtime manifest: {path}")
    return data


def verify_local_group(directory: Path, ops: str, bundle: KernelManifest) -> Path:
    """按本机固定文件名校验本地程序组，清单不能指定可执行路径。"""
    platform = kernel_platform(ops)
    names = kernel_programs(ops)
    group = directory / platform
    if group.is_symlink() or not group.is_dir() or {p.name for p in group.iterdir()} != set(names):
        raise AppError(f"Unexpected native group: {group}")
    verify_kernel_files(bundle, group, {f"{platform}/{name}": name for name in names})
    return group / names[0]


if __name__ == '__main__':
    pass
