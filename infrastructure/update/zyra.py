# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""以固定的宿主安装器执行离线核验、首次安装和后台更新。"""

import asyncio
import contextlib
import json
import os
import platform
import re
import stat
import subprocess
import sys
import time
import typing
from dataclasses import dataclass
from pathlib import Path

from pydantic import (
    BaseModel,
    Field,
)

from infrastructure.config.paths import is_packaged_executable
from infrastructure.errors import AppError
from infrastructure.platform.file_lock import FileLease
from metadata import const
from observability import observe
from protocol.schema.json_value import (
    JsonObject,
    JsonValue,
)

INSTALLER = "zyra.exe" if sys.platform == "win32" else "zyra"
MAX_METADATA = 65536
_BACKGROUND: set[asyncio.Task[None]] = set()


def native_target() -> str:
    """按当前进程平台和处理器架构核对发行目标。"""
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(
        platform.machine().lower()
    )
    if not arch:
        raise ValueError("Unsupported runtime target")
    return f"{sys.platform}-{arch}"


def packaged_process() -> bool:
    """发行程序固定使用内嵌安装器与客户端隔离目录，仅源码开发允许覆盖。"""
    return bool(getattr(sys, "frozen", False) or hasattr(sys.modules[__name__], "__compiled__")
                or is_packaged_executable(sys.executable))


def installer_path(application_root: Path | None) -> Path:
    """只采用宿主指定的位置和安装包入口，禁止从工作区或 PATH 搜索。"""
    if packaged_process():
        return Path(sys.executable).resolve().parent / INSTALLER
    override = os.environ.get("ZYRA_BIN")
    if override:
        return Path(override)
    return (application_root or Path(__file__).resolve().parents[2]) / INSTALLER


def runtime_environment(environment: typing.Mapping[str, str]) -> dict[str, str]:
    """安装器和本地运行库不继承发布凭据、签名密钥或其他服务的授权。"""
    return {
        key: value for key, value in environment.items()
        if key.upper() not in {"HELIX_MCP_AUTH_KEY", "ZYRA_PROGRESS", "SKY_SIGNING_KEY", "AGENT_MODEL_KEY"}
        and not key.upper().startswith(("PUBLIC_RUNTIME_", "SKY_R2_", "RUNTIME_R2_"))
    }


def is_link_or_reparse_point(path: Path) -> bool:
    """不跟随链接，按文件属性识别符号链接和 Windows 目录联接等重解析点。"""
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def installer_available(installer: Path) -> bool:
    """执行前检查安装器是绝对路径下的非空可执行普通文件。"""
    if not installer.is_absolute() or ".." in installer.parts:
        return False
    if sys.platform == "win32" and installer.suffix.lower() != ".exe":
        return False
    try:
        info = installer.lstat()
        return stat.S_ISREG(info.st_mode) and info.st_size > 0 and os.access(installer, os.X_OK)
    except (OSError, ValueError):
        return False


def _unique_fields(pairs: list[tuple[str, JsonValue]]) -> JsonObject:
    """拒绝不同解析器可能以不同顺序覆盖的重复字段。"""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate runtime metadata field")
    return fields


def parse_metadata(data: bytes) -> JsonObject:
    """按相同大小与字段约束读取安装回执和发行清单。"""
    if len(data) > MAX_METADATA:
        raise ValueError("Oversized runtime metadata")
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_fields)
    except RecursionError as exc:
        raise ValueError("Invalid runtime metadata depth") from exc
    if not isinstance(value, dict):
        raise ValueError("Invalid runtime metadata")
    return value


class Receipt(BaseModel, strict=True):
    """描述安装器已验证的不可变版本，宿主仍须核对本平台的固定入口。"""

    component: str
    target: str
    version: str = Field(min_length=1)
    manifestSha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    root: str
    entry: str
    node: str | None = None

    @classmethod
    def parse(cls, data: bytes, component: str, target: str) -> "Receipt":
        """拒绝跨组件、跨平台、路径越界和未绑定摘要的回执。"""
        value = cls.model_validate(parse_metadata(data))
        root = Path(value.root)
        folder = value.manifestSha256[:16] if component in {"rg", "kernel", "sky"} else value.manifestSha256
        if (
            value.component != component or value.target != target
            or not root.is_absolute() or ".." in root.parts
            or root.name != folder or is_link_or_reparse_point(root) or not root.is_dir()
            or (component == "kernel" and root.parent.name != "bin")
            or (component == "sky" and root.parts[-3:-1] != ("runtimes", "cua_node"))
        ):
            raise ValueError("Unexpected runtime receipt")
        return value


class _Discovery(BaseModel, strict=True):
    """只在签名源公布新的候选版本且当前未被手动回滚时安排升级。"""

    component: str
    target: str
    currentManifestSha256: str
    desiredManifestSha256: str
    latestManifestSha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    latestVersion: str | None = None
    updateAvailable: bool


async def _progress(stream: asyncio.StreamReader, state: dict[str, JsonValue]) -> None:
    """消费安装器的诊断管道，只将有界的传输计数交给原进度界面。"""
    started = time.monotonic()
    async for line in stream:
        match = re.fullmatch(rb"zyra-progress (\d{1,12}) (\d{1,12})", line.strip())
        if match:
            done, total = int(match[1]), int(match[2])
            if 0 <= done <= total and total:
                state.update(
                    stage="verifying" if done == total else "downloading", phase=done / total,
                    done=done, total=total, speed=done / max(0.001, time.monotonic() - started),
                )


@dataclass(frozen=True)
class RuntimeSource:
    """固定客户端及签名源。每次调用都由同一安装器持锁读取或切换版本。"""

    installer: Path
    component: str
    target: str
    metadata: Path
    expected_version: str | None = None

    async def invoke(
        self, action: str, *, candidate: str | None = None, progress: dict[str, JsonValue] | None = None,
    ) -> bytes | None:
        """每次重新检查安装器，取消和超时时回收进程，禁止把诊断当回执。"""
        if not installer_available(self.installer):
            raise ValueError("Missing trusted Zyra installer. Configure an absolute ZYRA_BIN.")
        args = ["--candidate", candidate] if candidate else []
        if self.component == "kernel" and action != "check":
            if not self.expected_version or self.expected_version == "0+unknown":
                raise ValueError("Missing kernel version")
            args.extend(("--expected-version", self.expected_version))
            if action != "verify":
                args.append("--require-dynamic-tools")
        environment = runtime_environment(os.environ)
        if packaged_process():
            environment = {k: v for k, v in environment.items()
                           if k.upper() not in {"ZYRA_INSTALL_ROOT", "EIDOS_INSTALL_ROOT", "ZYRA_BIN"}}
        if progress is not None:
            environment["ZYRA_PROGRESS"] = "1"
        process = await asyncio.create_subprocess_exec(
            str(self.installer), action, self.component, "--client", const.APP_NAME, *args,
            cwd=self.installer.parent, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE if progress is not None else asyncio.subprocess.DEVNULL,
            env=environment,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        try:
            if progress is not None and process.stderr is not None:
                await _progress(process.stderr, progress)
            stdout, _ = await process.communicate()
            if len(stdout) > MAX_METADATA:
                raise ValueError("Oversized runtime response")
            return stdout if process.returncode == 0 else None
        finally:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()

    async def receipt(
        self, action: str, *, candidate: str | None = None, progress: dict[str, JsonValue] | None = None,
    ) -> Receipt:
        """只接收请求平台和组件的已验证回执。"""
        data = await self.invoke(action, candidate=candidate, progress=progress)
        if data is None:
            raise ValueError(f"Zyra could not {action} {self.component}")
        return self.parse_receipt(data)

    def parse_receipt(self, data: bytes) -> Receipt:
        """确保离线和联网返回的安装版本都与宿主约束一致。"""
        receipt = Receipt.parse(data, self.component, self.target)
        if self.expected_version is not None and receipt.version != self.expected_version:
            raise ValueError("Runtime version does not match pinned version")
        return receipt

    async def upgrade(
        self, validate: typing.Callable[[Receipt], None], *, expected: str | None = None,
        progress: dict[str, JsonValue] | None = None,
    ) -> Receipt:
        """在选择新版本之前运行宿主协议或平台检查，用摘要约束原子切换。"""
        ready = await self.receipt("prepare", progress=progress)
        if expected is not None and expected != ready.manifestSha256:
            raise ValueError("Candidate changed during preparation")
        await asyncio.to_thread(validate, ready)
        selected = await self.receipt("activate", candidate=ready.manifestSha256)
        if selected != ready:
            raise ValueError("Activated runtime differs from candidate")
        return selected

    def _claim_check(self) -> bool:
        """以跨进程短锁限制同一组件的后台检查频率，失败不影响本地启动。"""
        self.metadata.mkdir(parents=True, exist_ok=True)
        lease = FileLease(self.metadata / "discovery.lock", exclusive=True)
        try:
            stamp = self.metadata / "last-check"
            if stamp.exists() and 0 <= time.time() - stamp.stat().st_mtime < 86400:
                return False
            stamp.touch()
            return True
        finally:
            lease.close()

    async def _refresh(self, active: Receipt, validate: typing.Callable[[Receipt], None]) -> None:
        """每天最多查询一次。保留手动回滚的选择，失败时继续使用原有入口。"""
        try:
            if not await asyncio.to_thread(self._claim_check):
                return
            async with asyncio.timeout(900):
                data = await self.invoke("check")
                if data is None:
                    raise ValueError("Runtime discovery failed")
                info = _Discovery.model_validate_json(data)
                if (
                    info.component == self.component and info.target == self.target
                    and (self.expected_version is None or info.latestVersion == self.expected_version)
                    and info.currentManifestSha256 == active.manifestSha256 and info.updateAvailable
                    and info.latestManifestSha256 != info.desiredManifestSha256
                ):
                    await self.upgrade(validate, expected=info.latestManifestSha256)
                    observe("runtime.update.ready", component=self.component)
        except (AppError, OSError, ValueError, RecursionError) as error:
            observe("runtime.update.deferred", component=self.component, reason=type(error).__name__)

    def schedule(self, active: Receipt, validate: typing.Callable[[Receipt], None]) -> None:
        """保存后台任务至其完成，现有进程仍使用原始绝对路径。"""
        task = asyncio.create_task(self._refresh(active, validate))
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)


if __name__ == '__main__':
    pass
