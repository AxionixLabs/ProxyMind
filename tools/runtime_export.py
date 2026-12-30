# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""在独立目录生成可发布的公开对象，只通过公开下载地址读取发行状态。"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import typing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from infrastructure.errors import AppError
from tools.runtime_feed import (
    LIMITS,
    TARGETS,
    CatalogEntry,
    Channel,
    Document,
    Publisher,
    download_base,
)

BASE = "https://runtimes.appserverx.com"


def build_environment(environment: typing.Mapping[str, str]) -> dict[str, str]:
    """只在构建子进程中补齐工具链路径，隔离签发密钥、发布凭据和外部安装器配置。"""
    env = {
        key: value for key, value in environment.items()
        if not key.upper().startswith(("PUBLIC_RUNTIME_", "SKY_R2_", "RUNTIME_R2_", "ZYRA_", "EIDOS_"))
        and key.upper() not in {"NODE_AUTH_TOKEN", "NPM_TOKEN"}
    }
    paths = env.get("PATH", os.defpath).split(os.pathsep)
    if os.name == "posix":
        versions = Path(env.get("NVM_DIR", Path.home() / ".nvm")) / "versions/node"
        candidates = [
            path for path in versions.glob("v24.*.*")
            if re.fullmatch(r"v24\.\d+\.\d+", path.name) and (path / "bin/npm").is_file()
        ]
        if candidates:
            node = max(candidates, key=lambda path: tuple(map(int, path.name[1:].split("."))))
            paths.insert(0, str(node / "bin"))
    paths.append(str(Path(env.get("CARGO_HOME", Path.home() / ".cargo")) / "bin"))
    env["PATH"] = os.pathsep.join(paths)
    return env


def run(
    cwd: Path,
    *args: str,
    extra: dict[str, str] | None = None,
    capture: bool = False,
) -> str:
    """用参数数组运行构建步骤，限制发布凭据和旧安装器配置的继承。"""
    env = build_environment(os.environ)
    if args[0] == "git":
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
            env.pop(key, None)
    env.update(extra or {})
    program = shutil.which(args[0], path=env["PATH"])
    if not program:
        raise AppError(f"Missing build program: {args[0]}")
    result = subprocess.run(
        [program, *args[1:]], cwd=cwd, env=env, check=True,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout.decode("utf-8").strip() if capture else ""


@dataclass(frozen=True)
class Prepared:
    """本次构建的原生归档及其签名清单。"""

    archive: Path
    entry: CatalogEntry
    channel: Channel
    prior: Document | None
    signed: bytes
    sequence: int


def read_public(url: str) -> bytes | None:
    """只读取有限大小的元数据，连接异常、重定向或访问被拒均不能视为首次发行。"""
    try:
        with httpx.stream("GET", url, timeout=20, follow_redirects=False, headers={"Cache-Control": "no-cache"}) as response:
            if response.status_code == 404:
                return None
            if response.status_code != 200:
                raise AppError(f"无法核对公开发行记录，HTTP {response.status_code} {url}")
            data = bytearray()
            for chunk in response.iter_bytes(8192):
                data.extend(chunk)
                if len(data) > 65536:
                    raise AppError(f"公开发行记录过大 {url}")
            return bytes(data)
    except httpx.HTTPError as error:
        raise AppError(f"无法核对公开发行记录 {url} ({error})") from error


def current(publisher: Publisher, channel: Channel) -> Document | None:
    """先认证线上清单，再沿用序号和回滚版本。"""
    raw = read_public(channel.url)
    return None if raw is None else publisher.authenticate(channel, raw)


def local_publisher(station: str, environment: typing.Mapping[str, str]) -> Publisher:
    """优先使用显式签发配置。首次本机发行仅在整个平台尚无线上清单时创建持久密钥。"""
    target = TARGETS[station]
    base = download_base(environment.get("PUBLIC_RUNTIME_BASE_URL", BASE))
    if any(name in environment for name in (
        "PUBLIC_RUNTIME_SIGNING_KEY", "PUBLIC_RUNTIME_SIGNING_PEM", "PUBLIC_RUNTIME_PUBLIC_KEY",
    )):
        return Publisher.production({**environment, "PUBLIC_RUNTIME_BASE_URL": base})

    folder = Path.home() / ".config" / "agent-client" / "releases" / target
    private = folder / "signing.pem"
    public = folder / "signing.pub"
    if folder.is_symlink() or private.is_symlink() or public.is_symlink():
        raise AppError(f"签名目录或文件不能是符号链接 {folder}")
    if not private.exists() and not public.exists():
        for component in LIMITS:
            if read_public(Channel(base, component, target).url) is not None:
                raise AppError(f"已有线上签名清单，请恢复原签名文件到 {folder}")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        key = Ed25519PrivateKey.generate()
        pem = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        )
        with os.fdopen(os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(pem)
        with public.open("x", encoding="ascii") as stream:
            stream.write(Publisher(base, key).public_key)
        print(f"首次创建本机签名密钥，请妥善保管 {folder}，不要上传到公开桶", flush=True)
    if not private.is_file() or not public.is_file() or public.stat().st_size != 44:
        raise AppError(f"签名文件不完整，请恢复原文件 {folder}")
    if os.name == "posix" and private.stat().st_mode & 0o077:
        raise AppError(f"请将签名私钥权限设为 600 {private}")
    return Publisher.production({
        "PUBLIC_RUNTIME_BASE_URL": base,
        "PUBLIC_RUNTIME_SIGNING_KEY": str(private),
        "PUBLIC_RUNTIME_PUBLIC_KEY": public.read_text(encoding="ascii"),
    })


def prepare(publisher: Publisher, channel: Channel, entry: CatalogEntry, archive: Path) -> Prepared:
    """从已验签的公开版本递增序号，生成安装器和上传目录共用的清单。"""
    prior = current(publisher, channel)
    signed = publisher.issue(channel, entry, prior)
    document = publisher.authenticate(channel, signed)
    return Prepared(archive, entry, channel, prior, signed, document.sequence)


def write_asset(root: Path, publisher: Publisher, asset: Prepared) -> None:
    """只写固定的三个公开对象，校验签名、线上版本绑定和复制后的完整字节。"""
    channel = asset.channel
    entry = asset.entry
    if channel.base != publisher.base:
        raise ValueError("Unexpected manual release origin")
    if current(publisher, channel) != asset.prior:
        raise ValueError(f"Public version changed while building {channel.component}")
    document = publisher.authenticate(channel, asset.signed)
    if (document.sequence != asset.sequence or document.expiresAt <= time.time()
            or document.catalog.releases[0] != entry):
        raise ValueError("Unexpected signed release")
    binding = {"sha256": entry.sha256}
    record = read_public(f"{channel.directory}/{entry.version}/version.json")
    if record is not None and json.loads(record) != binding:
        raise ValueError(f"Immutable runtime version: {channel.component} {entry.version}")
    archive = root / urlsplit(entry.url).path.lstrip("/")
    archive.parent.mkdir(parents=True)
    if asset.archive.is_symlink() or not asset.archive.is_file() or asset.archive.stat().st_size != entry.bytes:
        raise ValueError("Unexpected runtime archive")
    shutil.copyfile(asset.archive, archive)
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != entry.sha256:
            raise ValueError("Runtime archive changed during export")
    (archive.parent / "version.json").write_text(json.dumps(binding), encoding="ascii")
    (root / channel.key).write_bytes(asset.signed)


def export(root: Path, publisher: Publisher, assets: tuple[Prepared, ...], *, manual: bool = True) -> Path:
    """每批单独落盘，全部通过才显示可上传目录，不混入旧包、密钥或构建中间文件。"""
    download_base(publisher.base)
    if not assets or len({item.channel.target for item in assets}) != 1:
        raise ValueError("Expected a single platform batch")
    if len({item.channel.component for item in assets}) != len(assets):
        raise ValueError("Duplicate runtime component")
    target = assets[0].channel.target
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".stage-", dir=root) as temporary:
        work = Path(temporary) / "objects"
        for asset in assets:
            write_asset(work, publisher, asset)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        destination = root / f"{target}-{stamp}-{Path(temporary).name.removeprefix('.stage-')}"
        work.rename(destination)
    print(f"R2 产物目录 {destination}", flush=True)
    if manual:
        print("将目录内的内容上传到 R2 桶根，保留子目录，先传版本目录，最后覆盖 stable.signed.json。未自动上传。")
    return destination


if __name__ == '__main__':
    pass
