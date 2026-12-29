# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import (
    dataclass,
    field,
)
from pathlib import Path

from agent.domain.mcp_authorization import McpAuthorizationStatus
from agent.protocol.json_value import ThawedJsonValue

__all__ = (
    "McpRuntime",
    "McpConfigReader",
    "McpAction",
    "McpConnectionState",
    "McpTransport",
    "McpSingleService",
    "McpAllServices",
    "McpControlRequest",
    "McpControlResult",
    "McpRuntimeSnapshot",
    "McpServiceSnapshot",
    "McpServiceOutcome",
    "McpServicesBusy",
)


McpAction = typing.Literal["start", "force", "stop", "restart", "status"]
McpConnectionState = typing.Literal["pending", "stopped", "starting", "ready", "stopping", "failed"]
McpTransport = typing.Literal["stdio", "streamable_http", "sse"]


class McpServicesBusy(RuntimeError):
    """报告使用范围仍占用的服务；拒绝交互关闭，不修改连接事实。"""

    def __init__(self, config_keys: tuple[str, ...]) -> None:
        """保存被占用的原始配置键以便调用方报告目标。"""
        self.config_keys = config_keys
        super().__init__("MCP services busy: " + ", ".join(config_keys))


@dataclass(frozen=True, slots=True)
class McpSingleService:
    """冻结原始配置键；取消导航和全量操作不属于此目标类型。"""

    config_key: str
    scope: typing.Literal["single"] = field(default="single", init=False)

    def __post_init__(self) -> None:
        """拒绝空目标，保留配置键本身的字节语义。"""
        if not isinstance(self.config_key, str) or not self.config_key.strip():
            raise ValueError("MCP service requires a non-empty configuration key")


@dataclass(frozen=True, slots=True)
class McpAllServices:
    """明确选择当前实例的全部服务，不使用配置键或取消值充当全量目标。"""

    scope: typing.Literal["all"] = field(default="all", init=False)


@dataclass(frozen=True, slots=True)
class McpControlRequest:
    """由调用方冻结目标上下文，运行时在执行前验证实例和工作区身份。"""

    runtime_id: str
    workspace: str
    action: McpAction
    target: McpSingleService | McpAllServices

    def __post_init__(self) -> None:
        """拒绝尚未解析的动作和缺少身份的控制请求。"""
        if not isinstance(self.target, (McpSingleService, McpAllServices)):
            raise TypeError("MCP control requires an explicit service target")
        if self.action not in ("start", "force", "stop", "restart", "status"):
            raise ValueError("Unknown MCP service action")
        if not isinstance(self.runtime_id, str) or not self.runtime_id.strip() or not isinstance(self.workspace, str) or not self.workspace.strip():
            raise ValueError("MCP service control requires runtime and workspace identities")


@dataclass(frozen=True, slots=True)
class McpServiceSnapshot:
    """投影配置和单连接事实；连接归适配器所有，前端不得据此持有 SDK 资源。"""

    config_key: str
    tool_prefix: str
    config_enabled: bool | None
    state: McpConnectionState
    transport: McpTransport
    tools: tuple[str, ...] = ()
    discovered: int = 0
    filtered: int = 0
    connection_error: str | None = None
    authorization: McpAuthorizationStatus = field(default_factory=McpAuthorizationStatus)


@dataclass(frozen=True, slots=True)
class McpServiceOutcome:
    """返回单目标操作结论；操作错误不覆盖仍健康的连接状态。"""

    config_key: str
    outcome: typing.Literal["applied", "unchanged", "disabled", "busy", "failed", "interrupted"]
    snapshot: McpServiceSnapshot | None
    operation_error: str | None = None


@dataclass(frozen=True, slots=True)
class McpControlResult:
    """绑定一次已执行请求与逐服务结论，前端不读取 SDK 对象推断结果。"""

    request: McpControlRequest
    services: tuple[McpServiceOutcome, ...]


@dataclass(frozen=True, slots=True)
class McpRuntimeSnapshot:
    """投影本地配置和连接事实；配置失败时仍保留可停止的已知连接。"""

    runtime_id: str
    workspace: str
    services: tuple[McpServiceSnapshot, ...]
    config_error: str | None = None


class McpRuntime(typing.Protocol):
    """宿主菜单持有工作区选择，从协议适配器接收内核快照。"""

    @property
    def restart_revision(self) -> str | None:
        """返回最近一次有效重启请求的版本，工作区切换后作废。"""
        ...

    def selections(self, servers: ThawedJsonValue) -> dict[str, bool]:
        """返回用户对下一次内核会话的临时启用选择。"""
        ...

    def observe(self, services: dict[str, McpServiceSnapshot]) -> None:
        """接收内核返回的服务状态，不保存连接对象。"""
        ...

    def observe_startup(self, name: str, state: McpConnectionState) -> None:
        """接收活动线程内单个服务的启动阶段，在完整快照到达前更新菜单。"""
        ...


class McpConfigReader(typing.Protocol):
    """定义 MCP 运行时读取有效配置所需的端口。"""

    @property
    def workspace(self) -> Path:
        """返回与配置同属一个活动上下文的工作目录。"""
        ...

    def load(self) -> dict[str, typing.Any]:
        """返回当前有效配置快照。"""
        ...


if __name__ == '__main__':
    pass
