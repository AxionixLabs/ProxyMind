# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""发行构建时准备上游固定版本的搜索工具，不在客户端执行下载脚本。"""

import hashlib
import io
import os
import stat
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

import httpx

VERSION = "15.2.0"
CACHE = Path(__file__).resolve().parents[1] / ".cache/runtime-rg"
ORIGIN = "https://github.com/BurntSushi/ripgrep/releases/download"
REDIRECT_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
NOTICES = ("COPYING", "UNLICENSE", "LICENSE-MIT", "README.md")


@dataclass(frozen=True)
class Asset:
    """固定上游平台归档及其中唯一可分发程序的摘要。"""

    target: str
    size: int
    sha256: str
    executable_sha256: str

    @property
    def root(self) -> str:
        """返回上游归档内的根目录名。"""
        return f"ripgrep-{VERSION}-{self.target}"

    @property
    def executable(self) -> str:
        """由目标平台确定程序名称，允许在异机上验证归档。"""
        return "rg.exe" if self.target.endswith("-windows-msvc") else "rg"

    @property
    def filename(self) -> str:
        """同时用作下载文件名和本地缓存键。"""
        return self.root + (".zip" if self.executable == "rg.exe" else ".tar.gz")

    def verified(self, data: bytes) -> bool:
        """对显式归档、缓存和网络响应使用完全相同的校验。"""
        return len(data) == self.size and hashlib.sha256(data).hexdigest() == self.sha256


ASSETS = {
    "darwin": Asset(
        "aarch64-apple-darwin", 1764284,
        "3750b2e93f37e0c692657da574d7019a101c0084da05a790c83fd335bad973e4",
        "a326a1fb48074202e9ad41e4cd1e389eeea372c8c6f7d7e80da81176d5d9430e",
    ),
    "win32": Asset(
        "x86_64-pc-windows-msvc", 1789611,
        "71b2fef860abe467217a538ff31de02f5258807c0129f771846f87bd029aafc5",
        "14231169855ec5205cf5a1b6f1db358ff4aed4247c86b69ce8aae647c77f6680",
    ),
}


def _download(asset: Asset) -> bytes:
    """仅跟随上游 HTTPS 资产跳转，读取不超过已固定的归档长度。"""
    url = httpx.URL(f"{ORIGIN}/{VERSION}/{asset.filename}")
    try:
        for _ in range(4):
            with httpx.stream(
                "GET", url, follow_redirects=False, timeout=30, headers={"Accept-Encoding": "identity"},
            ) as response:
                if response.is_redirect:
                    url = url.join(response.headers["location"])
                    if url.scheme != "https" or url.host not in REDIRECT_HOSTS or url.userinfo or url.port:
                        raise ValueError("Unexpected ripgrep release redirect")
                    continue
                if response.status_code != 200:
                    raise ValueError(f"Unexpected ripgrep release status: {response.status_code}")
                body = bytearray()
                for chunk in response.iter_raw(65536):
                    if len(body) + len(chunk) > asset.size:
                        raise ValueError("Oversized ripgrep archive")
                    body.extend(chunk)
                return bytes(body)
    except (httpx.HTTPError, httpx.InvalidURL, KeyError):
        raise ValueError(f"Could not download {asset.filename}") from None
    raise ValueError("Too many ripgrep release redirects")


def _archive(asset: Asset, archive: str | None) -> bytes:
    """显式归档不联网，缓存失效时仅使用已校验的原子替换。"""
    path = Path(archive) if archive is not None else CACHE / asset.filename
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("Expected a regular absolute RG_ARCHIVE path")
    if path.is_file():
        with path.open("rb") as stream:
            data = stream.read(asset.size + 1)
        if asset.verified(data):
            return data
    if archive is not None:
        raise ValueError(f"RG_ARCHIVE must match {asset.filename}")

    data = _download(asset)
    if not asset.verified(data):
        raise ValueError(f"Invalid digest for {asset.filename}")
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as scratch:
        candidate = Path(scratch) / asset.filename
        candidate.write_bytes(data)
        os.replace(candidate, path)
    return data


def _members(asset: Asset, data: bytes) -> dict[str, bytes]:
    """只读固定名称的程序和许可文件，不提取任意路径或链接。"""
    files: dict[str, bytes] = {}
    names = (asset.executable, *NOTICES)
    if asset.executable == "rg.exe":
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            for name in names:
                member = package.getinfo(f"{asset.root}/{name}")
                if stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG):
                    raise ValueError(f"Expected regular file: {name}")
                files[name] = package.read(member)
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for name in names:
                entry = tar.getmember(f"{asset.root}/{name}")
                if not entry.isfile():
                    raise ValueError(f"Expected regular file: {name}")
                stream = tar.extractfile(entry)
                if stream is None:
                    raise ValueError(f"Missing file: {name}")
                with stream:
                    files[name] = stream.read()
    if hashlib.sha256(files[asset.executable]).hexdigest() != asset.executable_sha256:
        raise ValueError(f"Unexpected executable for {asset.target}")
    return files


def prepare(ops: str, out: Path, archive: str | None) -> Path:
    """为原生制包生成单文件输入目录，随附许可和说明保留在同级目录。"""
    asset = ASSETS.get(ops)
    if asset is None:
        raise ValueError("Expected darwin or win32 for ripgrep")
    files = _members(asset, _archive(asset, archive))
    folder = out / "bin"
    notices = out / "licenses"
    folder.mkdir(parents=True)
    notices.mkdir()
    for name in NOTICES:
        (notices / name).write_bytes(files[name])
    executable = folder / asset.executable
    executable.write_bytes(files[asset.executable])
    if ops == "darwin":
        executable.chmod(0o755)
    return folder


if __name__ == '__main__':
    pass
