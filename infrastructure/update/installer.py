# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import hashlib
import os
import re
import tempfile
from abc import (
    ABC,
    abstractmethod,
)
from pathlib import Path

from infrastructure.errors import AppError
from infrastructure.update.runtime import UpgradeProgress
from infrastructure.update.zyra import (
    Receipt,
    RuntimeSource,
    installer_path,
)
from observability import observe
from protocol.schema.json_value import JsonValue


class RuntimeInstaller(ABC):
    """按会话固定可选组件入口，安装器独占版本选择和文件完整性校验。

    构造和下载确认界面的路径预览不访问网络。宿主额外验证协议、入口和平台签名，
    不会使用预览记录启动程序，也不会在已选进程下原地替换文件。
    """

    service: str
    label: str
    event_prefix: str

    @property
    @abstractmethod
    def entry(self) -> Path:
        """返回组件入口相对版本目录的固定路径。"""

    @abstractmethod
    def validate_files(self, directory: Path, version: str) -> None:
        """执行组件特有的入口或原生签名检查。"""

    def __init__(
        self, cache_root: Path, *, progress: UpgradeProgress | None = None, timeout: float = 900.0,
        platform: str = "win32", application_root: Path | None = None,
    ) -> None:
        """仅绑定本地元数据目录和受信安装器，不创建目录或启动进程。"""
        if platform not in {"win32", "darwin"}:
            raise ValueError(f"Unsupported {self.label} runtime platform: {platform}")
        self._platform = platform
        target = "darwin-arm64" if platform == "darwin" else "win32-x64"
        self._source = RuntimeSource(installer_path(application_root), self.service, target, cache_root / target)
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
        """返回当前组件的本地预览和检查记录目录。"""
        return self._source.metadata

    @property
    def _preview(self) -> Path:
        """安装器或安装根变更后重新确认下载，避免旧记录跳过新签名策略的首次准备。"""
        installer = self._source.installer
        try:
            info = installer.stat()
            revision = (info.st_size, info.st_mtime_ns, info.st_ino)
        except OSError:
            revision = None
        root = os.environ.get("ZYRA_INSTALL_ROOT") or os.environ.get("EIDOS_INSTALL_ROOT")
        identity = repr((str(installer), revision, root)).encode()
        return self.root / ("last-used-" + hashlib.sha256(identity).hexdigest()[:16])

    def current_path(self) -> Path | None:
        """确认下载前只读展示最近一次使用过的路径，不将其传给安装器或进程。"""
        if self._resolved is not None:
            return self._resolved
        try:
            with self._preview.open(encoding="utf-8") as stream:
                directory = Path(stream.read(32768))
            if (
                not directory.is_absolute() or ".." in directory.parts or directory.drive.startswith("\\\\")
                or not re.fullmatch(r"[a-f0-9]{64}", directory.name)
            ):
                return None
            path = directory / self.entry
            return path if path.is_file() else None
        except (OSError, ValueError):
            return None

    def _remember(self, directory: str) -> None:
        """原子保存下载确认界面的提示。元数据不可写不影响已核验的本地启动。"""
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.root) as scratch:
                preview = Path(scratch) / "last-used"
                preview.write_text(directory, encoding="utf-8")
                preview.replace(self._preview)
        except OSError:
            observe(f"{self.event_prefix}.preview_unavailable")

    def _validate(self, receipt: Receipt) -> None:
        """只接受版本目录下本平台规定的入口，再核对组件特有约束。"""
        root = Path(receipt.root)
        path = root / self.entry
        if receipt.entry != str(path) or path.is_symlink() or not path.is_file():
            raise ValueError(f"Unexpected {self.label} executable")
        self.validate_files(root, receipt.version)

    async def ensure(
        self, *, local: bool = False, refresh: bool = False, progress: UpgradeProgress | None = None,
    ) -> Path:
        """下载已获准时才允许首次安装。主动升级先验证候选，不接受离线成功。"""
        async with self._lock:
            if self._resolved is not None and not refresh:
                return self._resolved
            progress = progress if progress is not None else self._progress
            state: dict[str, JsonValue] = {"stage": "warming", "done": 0, "phase": 0.0, "name": self.label}
            try:
                if progress is not None:
                    await progress.start(state)
                async with asyncio.timeout(self._timeout):
                    receipt = await self._resolve(state, local=local, refresh=refresh)
                self._resolved = Path(receipt.entry)
                self._remember(receipt.root)
                observe(f"{self.event_prefix}.ready", version=receipt.version)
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
            except (OSError, ValueError, AppError):
                state["stage"] = "failed"
                raise
            finally:
                if progress is not None:
                    await progress.stop()

    async def _resolve(self, state: dict[str, JsonValue], *, local: bool, refresh: bool) -> Receipt:
        """已安装版本离线核验，后台更新仅影响下一次启动的进程。"""
        if refresh:
            state["stage"] = "connecting"
            return await self._source.upgrade(self._validate, progress=state)
        data = await self._source.invoke("verify")
        if data is None:
            if local:
                with contextlib.suppress(OSError):
                    self._preview.unlink(missing_ok=True)
                raise ValueError(f"{self.label} cache is damaged or unavailable")
            state["stage"] = "connecting"
            receipt = await self._source.receipt("ensure", progress=state)
        else:
            receipt = Receipt.parse(data, self.service, self._source.target)
        state["stage"] = "verifying"
        await asyncio.to_thread(self._validate, receipt)
        if data is not None:
            self._source.schedule(receipt, self._validate)
        return receipt


if __name__ == '__main__':
    pass
