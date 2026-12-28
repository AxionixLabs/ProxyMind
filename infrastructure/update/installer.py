# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import errno
import hashlib
import os
import shutil
import tempfile
import time
import zipfile
from abc import (
    ABC,
    abstractmethod,
)
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)

from infrastructure.errors import AppError
from infrastructure.platform.file_lock import FileLease
from infrastructure.update.runtime import (
    Upgrade,
    UpgradeProgress,
    run_threaded_phase,
)
from observability import observe
from protocol.client.manifest import fetch_manifest
from protocol.schema.json_value import JsonValue
from protocol.schema.runtime_manifest import (
    RuntimeManifest,
    RuntimeService,
)


class _InstalledFile(BaseModel):
    """记录安装时验证过的单个文件完整性。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    size: int = Field(ge=0)
    hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class _ReleaseIdentity(BaseModel):
    """记录不含签名地址的本地版本身份。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    version: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
    hash: str = Field(pattern=r"^[a-f0-9]{64}$")

    @property
    def directory(self) -> str:
        """生成不可跨目录的版本路径。"""
        return f"{self.version}-{self.hash[:16]}"


class _InstalledRelease(_ReleaseIdentity):
    """记录已完整安装的文件清单，供缓存复用前检查。"""

    files: dict[str, _InstalledFile]


def _digest(path: Path) -> _InstalledFile:
    """流式计算文件大小与摘要，不将运行库读入内存。"""
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return _InstalledFile(size=path.stat().st_size, hash=digest)


def _write_atomic(path: Path, content: str) -> None:
    """在同一卷落盘后原子替换小型安装记录。"""
    descriptor, temporary = tempfile.mkstemp(prefix=".record-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class RuntimeInstaller(ABC):
    """管理单个组件的版本缓存与进程内入口，实例随使用方存活。

    实现方只定义平台包布局与文件校验。持锁下载并原子发布后固定当前入口，
    其他进程升级不改变已选版本。构造和只读查询不创建目录或访问网络。
    """

    service: RuntimeService
    label: str
    event_prefix: str
    max_download: int
    request_timeout: float

    @property
    @abstractmethod
    def entry(self) -> Path:
        """返回组件入口相对版本目录的固定路径。"""

    @abstractmethod
    def _extract(self, archive: Path, runtime: Path) -> None:
        """仅在暂存目录中解压组件并恢复入口权限。"""

    @abstractmethod
    def _files(self, directory: Path) -> tuple[Path, ...]:
        """校验平台布局并返回安装记录之外的文件。"""

    def __init__(
        self, cache_root: Path, *, progress: UpgradeProgress | None = None, timeout: float = 900.0,
        platform: str = "win32",
    ) -> None:
        """保存缓存位置与安装总时限，不创建目录或访问网络。"""
        if platform not in {"win32", "darwin"}:
            raise ValueError(f"Unsupported {self.label} runtime platform: {platform}")
        self._platform = platform
        self._root = cache_root.expanduser().resolve() / ("macos-arm64" if platform == "darwin" else "win-x64")
        self._progress = progress
        self._timeout = timeout
        self._resolved: Path | None = None
        self._lock = asyncio.Lock()

    @property
    def selected(self) -> Path | None:
        """返回当前实例已经校验的入口。"""
        return self._resolved

    @property
    def root(self) -> Path:
        """返回组件的平台缓存目录。"""
        return self._root

    def current_path(self) -> Path | None:
        """只读预览已选入口，启动前仍须通过完整性校验。"""
        if self._resolved is not None:
            return self._resolved
        try:
            identity = _ReleaseIdentity.model_validate_json((self._root / "current.json").read_bytes())
        except (FileNotFoundError, ValueError):
            return None
        path = self._root / identity.directory / self.entry
        return path if path.is_file() else None

    async def ensure(
        self, *, local: bool = False, refresh: bool = False, progress: UpgradeProgress | None = None,
    ) -> Path:
        """完成版本选择、缓存校验或安装，取消不会启动半成品。"""
        async with self._lock:
            if self._resolved is not None and not refresh:
                return self._resolved
            progress = progress if progress is not None else self._progress
            state: dict[str, JsonValue] = {"stage": "warming", "done": 0, "phase": 0.0, "name": self.label}
            try:
                if progress is not None:
                    await progress.start(state)
                async with asyncio.timeout(self._timeout):
                    self._resolved = await self._resolve(state, local=local, refresh=refresh)
                state["stage"] = "done" if state["done"] else "ready"
                if state["done"]:
                    state.update(phase=1.0, speed=0.0, final_label="complete", final_icon="✓")
                return self._resolved
            except asyncio.CancelledError:
                state["stage"] = "cancelled"
                raise
            except TimeoutError as error:
                state["stage"] = "failed"
                raise TimeoutError(f"{self.label} installation exceeded {self._timeout:g} seconds; check the network and retry") from error
            except (OSError, ValueError, AppError, zipfile.BadZipFile):
                state["stage"] = "failed"
                raise
            finally:
                if progress is not None:
                    await progress.stop()

    async def _resolve(self, state: dict[str, JsonValue], *, local: bool, refresh: bool) -> Path:
        """按请求选择本地版本或查询清单，显式升级禁止静默使用离线版本。"""
        remote = None if local else await fetch_manifest(
            self.service, station="darwin" if self._platform == "darwin" else "win32",
            arch="arm64" if self._platform == "darwin" else "x64",
        )
        if refresh and remote is None:
            raise AppError(f"{self.label} manifest is unavailable")
        self._root.mkdir(parents=True, exist_ok=True)
        lease = await self._acquire_lease()
        try:
            await run_threaded_phase(self._clean_interrupted_install)
            if remote is None:
                identity = _ReleaseIdentity.model_validate_json((self._root / "current.json").read_bytes())
                directory = self._root / identity.directory
                if not await run_threaded_phase(self._valid_cache, directory, identity):
                    if local:
                        raise ValueError(f"{self.label} cache is damaged: {directory}")
                    raise ValueError(f"{self.label} is offline and no intact installed runtime is available")
                observe(f"{self.event_prefix}.cache_hit" if local else f"{self.event_prefix}.offline_cache", version=identity.version)
            else:
                identity = _ReleaseIdentity(version=remote.version, hash=remote.package.hash)
                directory = self._root / identity.directory
                if directory.exists():
                    if not await run_threaded_phase(self._valid_cache, directory, identity):
                        raise ValueError(
                            f"{self.label} cache is damaged: {directory}. Close active sessions and remove this version before retrying."
                        )
                    observe(f"{self.event_prefix}.cache_hit", version=identity.version)
                else:
                    await self._install(remote, identity, directory, state)
                _write_atomic(self._root / "current.json", identity.model_dump_json())
            executable = directory / self.entry
            observe(f"{self.event_prefix}.ready", version=identity.version, executable=str(executable))
            return executable
        finally:
            lease.close()

    async def _acquire_lease(self) -> FileLease:
        """等待跨进程安装锁，取消和进程退出由系统释放资源。"""
        while True:
            try:
                return FileLease(self._root / "install.lock", exclusive=True)
            except OSError as error:
                windows_conflict = getattr(error, "winerror", None) == 33
                posix_conflict = os.name != "nt" and error.errno in {errno.EAGAIN, errno.EACCES}
                if not windows_conflict and not posix_conflict:
                    raise
                await asyncio.sleep(0.1)

    def _clean_interrupted_install(self) -> None:
        """持锁清理上次进程退出留下的私有暂存目录，不触及发布版本。"""
        for path in self._root.glob(".install-*"):
            if path.is_dir() and not path.is_symlink() and path.resolve().is_relative_to(self._root.resolve()):
                shutil.rmtree(path)
        for path in self._root.glob(".record-*"):
            if path.is_file() and not path.is_symlink():
                path.unlink()

    def _valid_cache(self, directory: Path, identity: _ReleaseIdentity) -> bool:
        """核对完整文件集合和内容，缓存不接受缺失文件或静默变更。"""
        try:
            if directory.is_symlink():
                return False
            receipt = _InstalledRelease.model_validate_json((directory / ".installed.json").read_bytes())
            if receipt.version != identity.version or receipt.hash != identity.hash:
                return False
            files = self._files(directory)
            actual = {path.relative_to(directory).as_posix(): _digest(path) for path in files}
            return actual == receipt.files
        except (OSError, ValueError):
            return False

    async def _install(
        self, remote: RuntimeManifest, identity: _ReleaseIdentity, directory: Path, state: dict[str, JsonValue],
    ) -> None:
        """下载并校验自包含 ZIP，在同卷暂存完成后一次重命名发布。"""
        package = remote.package
        url = urlsplit(package.url)
        if url.scheme != "https" or not url.hostname or url.username or url.password:
            raise ValueError(f"{self.label} package requires an HTTPS download URL without credentials")
        if package.size > self.max_download:
            raise ValueError(f"{self.label} package exceeds download size limit")
        with tempfile.TemporaryDirectory(prefix=".install-", dir=self._root) as temporary:
            work = Path(temporary)
            archive = work / "runtime.zip"
            runtime = work / "runtime"
            started = time.perf_counter()
            done, digest = await Upgrade().download_archive(
                url=package.url, archive_path=archive, state=state, started=started,
                sha256_enabled=True, timeout=self.request_timeout, chunk_size=256 * 1024, expected_size=package.size,
            )
            if done != package.size or digest != package.hash:
                raise ValueError(f"{self.label} package size or SHA-256 differs from manifest")
            state["stage"] = "extracting"
            await run_threaded_phase(self._prepare, archive, runtime, identity)
            state["stage"] = "installing"
            runtime.rename(directory)
            observe(f"{self.event_prefix}.installed", version=identity.version, bytes=done)

    def _prepare(self, archive: Path, runtime: Path, identity: _ReleaseIdentity) -> None:
        """校验入口与文件集合，在发布前写入完整性记录。"""
        self._extract(archive, runtime)
        files = self._files(runtime)
        receipt = _InstalledRelease(
            version=identity.version, hash=identity.hash,
            files={path.relative_to(runtime).as_posix(): _digest(path) for path in files},
        )
        _write_atomic(runtime / ".installed.json", receipt.model_dump_json())


if __name__ == '__main__':
    pass
