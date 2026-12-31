# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Mapping
from pathlib import Path

from agent.protocol import RunCommand
from agent.protocol.json_value import (
    JsonValue,
    ThawedJsonValue,
    freeze_json,
    thaw_object,
)

ToolServiceState: typing.TypeAlias = typing.Literal[
    "stopped",
    "starting",
    "ready",
    "restarting",
    "failed",
    "closed",
]


class CapabilityError(RuntimeError):
    """表示模型、MCP、工具服务或文件能力已经归一化的失败。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: Mapping[str, JsonValue] | None = None,
    ) -> None:
        """校验并保存跨能力边界的稳定错误快照。"""
        normalized_code = str(code or "").strip()
        normalized_message = str(message or "").strip()
        if not normalized_code:
            raise ValueError("capability error code is required")
        if not normalized_message:
            raise ValueError("capability error message is required")
        if not isinstance(retryable, bool):
            raise TypeError("capability error retryable must be boolean")
        raw_details: Mapping[str, JsonValue] = details or {}
        if not isinstance(raw_details, Mapping):
            raise TypeError("capability error details must be an object")
        frozen_details = freeze_json(
            dict(raw_details),
            field_name="capability error details",
        )
        if not isinstance(frozen_details, Mapping):
            raise TypeError("capability error details must be an object")

        self.code = normalized_code
        self.retryable = retryable
        self._details = frozen_details
        super().__init__(normalized_message)

    @property
    def message(self) -> str:
        """返回稳定的错误消息。"""
        return str(self)

    @property
    def details(self) -> dict[str, ThawedJsonValue]:
        """返回错误细节的独立副本。"""
        return thaw_object(self._details, field_name="capability error details")

    def to_dict(self) -> dict[str, ThawedJsonValue]:
        """返回可写入事件或日志的错误快照。"""
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }


@typing.runtime_checkable
class ToolServiceCapability(typing.Protocol):
    """提供工具服务执行面的串行启停和就绪生命周期。"""

    @property
    def state(self) -> ToolServiceState:
        """返回当前生命周期状态。"""
        ...

    async def ensure_ready(self, *, wait_sec: float = 10.0) -> None:
        """确保执行面就绪。"""
        ...

    async def restart(self, *, wait_sec: float = 10.0) -> None:
        """重启执行面并等待再次就绪。"""
        ...

    async def stop(self) -> None:
        """停止执行面但保留能力对象。"""
        ...

    async def aclose(self) -> None:
        """关闭执行面并释放所有资源。"""
        ...


@typing.runtime_checkable
class FilesystemCapability(typing.Protocol):
    """提供限定根目录内的受控文件读写能力。"""

    async def read_text(self, path: str) -> str:
        """读取根目录内的 UTF-8 文本文件。"""
        ...

    async def write_text(self, path: str, content: str) -> None:
        """写入根目录内的 UTF-8 文本文件。"""
        ...

    async def exists(self, path: str) -> bool:
        """判断根目录内的路径是否存在。"""
        ...

    async def list_files(self, path: str = ".") -> tuple[str, ...]:
        """列出根目录内指定目录的直接文件项。"""
        ...

    async def aclose(self) -> None:
        """释放文件能力持有的资源。"""
        ...


@typing.runtime_checkable
class EnvironmentSnapshotCapability(typing.Protocol):
    """为新 Turn 捕获经正式协议校验的客户端环境事实。

    实现方可以缓存进程级静态探测结果，但每次捕获必须返回独立快照；application
    会把它冻结进提交命令，后续排队、恢复和执行不得重新读取本机环境。
    """

    def capture(
        self,
        *,
        cwd: str | Path,
        workspace_root: str | Path,
        providers: Mapping[str, Mapping[str, JsonValue]] | None = None,
    ) -> Mapping[str, JsonValue]:
        """返回一个新 Turn 的完整环境快照。"""
        ...

    def clear_cache(self) -> None:
        """清除实现持有的可复用环境探测事实。"""
        ...


class ModelCapabilityError(CapabilityError):
    """表示模型能力边界已经将传输或协议失败归一化。

    capability adapter 负责创建此异常并提供稳定错误码；runtime 只读取公开字段，
    将其写入本轮终态和持久事件，不得依赖具体 HTTP 客户端异常类型。
    """

    pass


class TurnExecutorResult(typing.Protocol):
    """约束主动 Turn 执行结果必须提供稳定状态和协议字典。"""

    status: str

    def to_dict(self) -> dict[str, typing.Any]:
        """返回不包含运行时对象的结构化结果。"""
        ...


TurnResultValue = typing.TypeVar(
    "TurnResultValue",
    bound=TurnExecutorResult,
    covariant=True,
)


class TurnExecutor(typing.Protocol[TurnResultValue]):
    """执行一个已固定身份的主动 Turn，不持有 Session 状态。"""

    async def __call__(
        self,
        command: RunCommand,
    ) -> TurnResultValue:
        """执行命令并返回具有稳定 status 的结果。"""
        ...


if __name__ == '__main__':
    pass
