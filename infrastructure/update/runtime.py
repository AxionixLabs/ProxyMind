# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import hashlib
import stat
import time
import typing
import zipfile
from pathlib import (
    Path,
    PurePosixPath,
    PureWindowsPath,
)

import httpx

from infrastructure.errors import AppError
from infrastructure.platform import signals
from observability import observe
from protocol.transport.http_client import open_http_client

ThreadResult = typing.TypeVar("ThreadResult")


async def run_threaded_phase(
    function: typing.Callable[..., ThreadResult],
    /,
    *args: typing.Any,
    **kwargs: typing.Any
) -> ThreadResult:
    """在线程阶段结束后再传播外层取消。"""
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))

    cancellation: asyncio.CancelledError | None = None
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError as error:
            if task.cancelled():
                raise
            cancellation = error
    if cancellation is not None:
        raise cancellation
    return result


class UpgradeProgress(typing.Protocol):

    async def start(self, state: dict[str, typing.Any]) -> None:
        """启动升级进度展示。"""
        ...

    async def stop(self) -> None:
        """停止升级进度展示。"""
        ...


class Upgrade:
    """为可选运行时提供流式下载和受限归档解压。"""

    @staticmethod
    def set_stage(
        state: dict[str, typing.Any],
        stage: str,
        *,
        phase: float | None = None,
        speed: float | None = None
    ) -> None:
        """更新下载流程的阶段状态。"""
        state["stage"] = stage
        observe("upgrade.stage", stage=stage)
        if phase is not None:
            state["phase"] = phase
        if speed is not None:
            state["speed"] = speed

    @staticmethod
    def download_error(exc: Exception) -> AppError:
        """将下载阶段异常转换为统一的安装错误。"""
        if isinstance(exc, httpx.HTTPStatusError):
            code = exc.response.status_code
            if code in {401, 403}:
                return AppError(f"Install failed: download unauthorized status={code}")
            if code in {502, 503, 504}:
                return AppError(f"Install failed: download service unavailable status={code}")
            return AppError(f"Install failed: download http status={code}")

        if isinstance(exc, httpx.TimeoutException):
            return AppError(f"Install failed: download timeout: {type(exc).__name__}")

        if isinstance(exc, httpx.ConnectError):
            return AppError("Install failed: download connection failed")

        if isinstance(exc, httpx.HTTPError):
            return AppError(f"Install failed: download request failed: {type(exc).__name__}")

        return AppError(f"Install failed: download failed: {type(exc).__name__}: {exc}")

    @staticmethod
    def safe_extract_zip(
        archive_path: Path, extract_dir: Path, *, max_bytes: int = 2 * 1024**3, max_files: int = 20000,
    ) -> None:
        """校验 zip 成员路径后解压到指定目录。"""
        extract_root = extract_dir.resolve()

        with zipfile.ZipFile(archive_path, "r") as zf:
            members = zf.infolist()
            if len(members) > max_files or sum(info.file_size for info in members) > max_bytes:
                raise AppError("Install failed: archive exceeds extraction limits")
            seen: set[str] = set()
            for info in members:
                raw_name = info.filename
                member = PurePosixPath(raw_name)
                windows = PureWindowsPath(raw_name)
                parts = raw_name.rstrip("/").split("/")
                mode = stat.S_IFMT(info.external_attr >> 16)
                if (member.is_absolute() or windows.drive or "\\" in raw_name
                        or any(part in {"", ".", ".."} or part.endswith((".", " "))
                               or ":" in part or PureWindowsPath(part).is_reserved() for part in parts)
                        or mode not in {0, stat.S_IFREG, stat.S_IFDIR}):
                    raise AppError(f"Install failed: unsafe archive path: {raw_name}")
                key = member.as_posix().casefold()
                if key in seen:
                    raise AppError("Install failed: duplicate archive member")
                seen.add(key)
                target = (extract_root / member).resolve()
                if target == extract_root:
                    continue
                if not target.is_relative_to(extract_root):
                    raise AppError(f"Install failed: unsafe archive path: {raw_name}")

            zf.extractall(extract_root)

    async def download_archive(
        self,
        *,
        url: str,
        archive_path: Path,
        state: dict[str, typing.Any],
        started: float,
        sha256_enabled: bool,
        timeout: float,
        chunk_size: int,
        expected_size: int | None = None,
    ) -> tuple[int, str | None]:
        """下载远端归档文件并更新进度状态。"""
        done = 0
        hasher = hashlib.sha256() if sha256_enabled else None

        self.set_stage(state, "connecting")

        try:
            async with open_http_client(lambda: httpx.AsyncClient(timeout=timeout, follow_redirects=True)) as client:
                async with client.stream("GET", url) as resp:
                    if resp.status_code == 404:
                        raise AppError("No runtime package was found.")

                    resp.raise_for_status()

                    total = int(resp.headers.get("content-length") or 0)
                    if expected_size is not None and total not in {0, expected_size}:
                        raise AppError("Install failed: download size differs from manifest")
                    state["total"] = total
                    self.set_stage(state, "downloading")

                    with open(archive_path, "wb") as f:
                        async for chunk in resp.aiter_bytes(chunk_size=chunk_size):
                            if not chunk: continue

                            size = len(chunk)
                            done += size
                            if expected_size is not None and done > expected_size:
                                raise AppError("Install failed: download exceeds manifest size")
                            f.write(chunk)

                            if hasher is not None:
                                hasher.update(chunk)

                            elapsed = max(0.001, time.perf_counter() - started)

                            state["done"] = done
                            state["speed"] = done / elapsed

                            if total > 0:
                                state["phase"] = min(1.0, done / total)

                    if 0 < total != done:
                        raise AppError(
                            f"Install failed: incomplete download expect={total} actual={done}"
                        )

        except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
            raise
        except AppError:
            raise
        except Exception as e:
            if signals.task_interrupt_active():
                raise asyncio.CancelledError from e
            raise self.download_error(e) from e

        return done, hasher.hexdigest().lower() if hasher is not None else None


if __name__ == '__main__':
    pass
