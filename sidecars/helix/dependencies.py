# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

"""为原生构建准备固定版本的外部工具，保留已有的本地开发目录。"""

import gzip
import hashlib
import platform
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

import certifi

ROOT = Path(__file__).resolve().parent
ANDROID = "https://dl.google.com/android/repository/platform-tools_r35.0.2-"
K6 = "https://github.com/grafana/k6/releases/download/v2.4.0/k6-v2.4.0-"
MEDIA = "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/"


@dataclass(frozen=True)
class Download:
    """固定下载来源、摘要和允许写入的文件，空成员名表示单文件。"""

    url: str
    sha256: str
    files: tuple[tuple[str, str], ...]


def downloads(system: str) -> tuple[Download, ...]:
    """只选择对应架构的程序、运行依赖和许可文件。"""
    if system == "darwin":
        android, cpu, media, suffix = "darwin", "macos-arm64", "darwin-arm64", ""
        libraries = ("lib64/libc++.dylib",)
        hashes = (
            "1820078db90bf21628d257ff052528af1c61bb48f754b3555648f5652fa35d78",
            "5715745adf4e5ebc92965b26b7785e54e685a370466448cb587b383330a24f20",
            "8923876afa8db5585022d7860ec7e589af192f441c56793971276d450ed3bbfa",
            "d986a8ec7b030899fe66a8a288ed809a3543338705a3ce178cfb85869c5d80be",
            "cb48bf09a11f5fb576cddb0431c8f5ed0a60157a9ec942adffc13907cbe083f2",
        )
    elif system == "win32":
        android, cpu, media, suffix = "win", "windows-amd64", "win32-x64", ".exe"
        libraries = ("AdbWinApi.dll", "AdbWinUsbApi.dll", "libwinpthread-1.dll")
        hashes = (
            "2975a3eac0b19182748d64195375ad056986561d994fffbdc64332a516300bb9",
            "aaa90b3afc336faf90172c7addf45c4f41305f6f188e3d564f79466e80ac68e3",
            "8883a3dffbd0a16cf4ef95206ea05283f78908dbfb118f73c83f4951dcc06d77",
            "f309e6223ad89d2fe54bccd420a7709b66fd27540674e92309578ed491a43c8d",
            "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903",
        )
    else:
        raise ValueError(f"Unsupported system: {system}")
    tools = ("adb" + suffix, "NOTICE.txt", "source.properties", *libraries)
    return (
        Download(f"{ANDROID}{android}.zip", hashes[0],
                 tuple((f"platform-tools/{name}", f"platform-tools/{name}") for name in tools)),
        Download(f"{K6}{cpu}.zip", hashes[1], ((f"k6-v2.4.0-{cpu}/k6{suffix}", f"k6/k6{suffix}"),)),
        Download(f"{MEDIA}ffmpeg-{media}.gz", hashes[2], (("", f"ffmpeg/bin/ffmpeg{suffix}"),)),
        Download(f"{MEDIA}ffprobe-{media}.gz", hashes[3], (("", f"ffmpeg/bin/ffprobe{suffix}"),)),
        Download(f"{MEDIA}{media}.LICENSE", hashes[4], (("", "ffmpeg/LICENSE"),)),
    )


def verified(path: Path, expected: str) -> bool:
    """缓存和新下载的字节使用相同的摘要校验。"""
    if not path.is_file() or path.is_symlink():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected


def fetch(source: Download, cache: Path) -> Path:
    """重试临时网络故障，只有完整通过校验的文件才能进入缓存。"""
    path = cache / source.url.rsplit("/", 1)[1]
    if verified(path, source.sha256):
        return path
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=certifi.where())
    with tempfile.TemporaryDirectory(dir=cache) as scratch:
        pending = Path(scratch) / "download"
        for attempt in range(3):
            try:
                with urllib.request.urlopen(source.url, timeout=90, context=context) as response, pending.open("wb") as stream:
                    shutil.copyfileobj(response, stream, 1024**2)
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2 ** attempt)
        if not verified(pending, source.sha256):
            raise ValueError(f"SHA-256 mismatch for {path.name}")
        pending.replace(path)
    return path


def install(source: Download, cache: Path, root: Path) -> None:
    """从已校验的归档中按固定映射取文件，不使用归档提供的输出路径。"""
    path = fetch(source, cache)
    for member, relative in source.files:
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as output:
            if member:
                with zipfile.ZipFile(path) as archive, archive.open(member) as stream:
                    shutil.copyfileobj(stream, output)
            elif path.suffix == ".gz":
                with gzip.open(path, "rb") as stream:
                    shutil.copyfileobj(stream, output)
            else:
                with path.open("rb") as stream:
                    shutil.copyfileobj(stream, output)


def check_tools(root: Path, system: str) -> None:
    """只启动本次从校验过的归档解出的程序，检查架构、权限和动态库。"""
    suffix = ".exe" if system == "win32" else ""
    for name in ("platform-tools/adb", "k6/k6", "ffmpeg/bin/ffmpeg", "ffmpeg/bin/ffprobe"):
        binary = root / (name + suffix)
        if not binary.is_file():
            continue
        if system == "darwin":
            binary.chmod(0o755)
        flag = "-version" if name.startswith("ffmpeg/") else "version"
        subprocess.run([str(binary), flag], check=True, timeout=30)


def missing_files(target: Path, sources: tuple[Download, ...]) -> list[str]:
    """按平台清单查找缺失或空的文件，拒绝通过链接写到工具目录之外。"""
    if target.resolve() != target or (target.exists() and not target.is_dir()):
        raise ValueError(f"Invalid tools directory: {target}")
    missing = []
    for source in sources:
        for _, relative in source.files:
            path = target / relative
            if path.resolve() != path or (path.exists() and not path.is_file()):
                raise ValueError(f"Invalid tool path: {path}")
            if not path.is_file() or not path.stat().st_size:
                missing.append(relative)
    return missing


def prepare(system: str, root: Path, cache: Path) -> None:
    """仅获取缺件所在的归档，在暂存区验收后补齐本机工具。"""
    sources = downloads(system)
    root = root.parent.resolve() / root.name
    target = root / ("macos" if system == "darwin" else "windows")
    missing = missing_files(target, sources)
    if not missing:
        return
    print(f"Preparing native tools in {target}: {', '.join(missing)}", flush=True)
    root.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as scratch:
        staging = Path(scratch) / "tools"
        for source in sources:
            if any(relative in missing for _, relative in source.files):
                install(source, cache, staging)
        for relative in missing:
            if not (staging / relative).stat().st_size:
                raise ValueError(f"Empty tool file: {relative}")
        check_tools(staging, system)
        if missing_files(target, sources) != missing:
            raise RuntimeError(f"Tool directory changed during preparation: {target}")
        if not target.exists():
            staging.rename(target)
            return
        for relative in missing:
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            (staging / relative).replace(destination)


def main() -> None:
    """按本机平台准备工具服务的构建输入。"""
    machines = {"darwin": {"arm64", "aarch64"}, "win32": {"amd64", "x86_64"}}
    if platform.machine().lower() not in machines.get(sys.platform, set()):
        raise ValueError("Expected macOS ARM64 or Windows x64")
    prepare(sys.platform, ROOT / "requires", ROOT.parents[1] / ".cache/runtime-tools")


if __name__ == "__main__":
    main()
