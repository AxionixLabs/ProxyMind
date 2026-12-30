# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import os
import typing
from dataclasses import dataclass
from pathlib import Path

from agent.domain.approvals import ManagedNetworkRule
from agent.domain.policies import NetworkAccess
from .capabilities import ProcessCapability
from .interactive_process import InteractiveProcessCapability
from .network import (
    NetworkBlockedHandlerFactory,
    NetworkPolicyPort,
)
from .process_tools import WorkspaceProcessPort

__all__ = (
    "CodingFactory",
    "CodingRuntime",
    "NetworkRuleStore",
    "NetworkRuleStoreFactory",
    "FileSearchMatch",
    "FileSearchPort",
    "FileSearchQuery",
    "FileSearchUpdate",
    "WorkspaceChangePort",
    "WorkspaceCodingPort",
    "WorkspaceResources",
    "WorkspaceRoot",
    "WorkspaceRuntime",
    "WorkspaceRuntimeFactory",
)

WorkspaceRoot: typing.TypeAlias = str | os.PathLike[str]


@dataclass(frozen=True, slots=True)
class FileSearchMatch:
    """保存工作区相对路径，命中位置按正斜杠路径的 Python 字符下标计。"""

    relative: str
    is_directory: bool
    indices: tuple[int, ...] = ()


FileSearchQuery: typing.TypeAlias = typing.Callable[[str], typing.Awaitable[None]]
FileSearchUpdate: typing.TypeAlias = typing.Callable[[str, tuple[FileSearchMatch, ...]], None]


class FileSearchPort(typing.Protocol):
    """由内核适配器提供按工作区隔离的搜索，调用方退出上下文时释放连接。"""

    def open(self, root: Path, publish: FileSearchUpdate) -> typing.AsyncContextManager[FileSearchQuery]:
        """提交词变更无需等待索引完成。菜单存续期间按原词发布零到多次完整快照。"""
        ...


@dataclass(frozen=True)
class WorkspaceResources:
    """保存待提交的工作区能力；创建方负责未提交资源的关闭。"""

    coding: "WorkspaceCodingPort"
    network_rules: "NetworkRuleStore"


class WorkspaceChangePort(typing.Protocol):
    """由 Harness 持有一次工作区切换，根会话结束后同步提交，调用方负责收尾。"""

    def commit(self) -> None:
        """提交已准备的依赖，不执行配置解析或外部 I/O。"""
        ...

    async def finish(self) -> tuple[str, ...]:
        """释放未采用或退役的资源，并返回可展示的清理错误。"""
        ...


class CodingRuntime(typing.Protocol):
    """定义工作区编码能力的资源生命周期契约。"""


    async def close(self) -> None:
        """释放编码能力持有的全部资源。"""
        ...


class WorkspaceCodingPort(
    CodingRuntime,
    WorkspaceProcessPort,
    typing.Protocol,
):
    """聚合一个工作区内共享生命周期的命令与进程能力。"""


class NetworkRuleStore(typing.Protocol):
    """由工作区配置层保存受管代理的授权。"""

    def persist_network_rule(self, rule: ManagedNetworkRule) -> Path:
        """追加已经确认的网络规则。"""
        ...


class CodingFactory(typing.Protocol):
    """定义组合根创建工作区编码能力的工厂契约。"""

    def __call__(
        self,
        *,
        root: WorkspaceRoot,
        application_layout: object | None,
        process_capability: ProcessCapability | None = None,
        interactive_process_capability: InteractiveProcessCapability | None = None,
        network_access: NetworkAccess = "restricted",
        network_policy: NetworkPolicyPort | None = None,
        network_blocked_handler_factory: NetworkBlockedHandlerFactory | None = None,
    ) -> WorkspaceCodingPort:
        ...


class NetworkRuleStoreFactory(typing.Protocol):
    """定义组合根创建工作区网络规则的工厂契约。"""

    def __call__(self, *, workspace_root: WorkspaceRoot) -> NetworkRuleStore:
        ...


class WorkspaceRuntime(typing.Protocol):
    """定义 Controller 消费的工作区资源生命周期边界。"""

    coding: WorkspaceCodingPort
    network_rules: NetworkRuleStore

    def prepare(
        self, workspace_root: WorkspaceRoot, *, network_access: NetworkAccess,
    ) -> WorkspaceResources:
        """准备新工作区资源，保留当前资源的所有权。"""
        ...

    def activate(self, resources: WorkspaceResources) -> WorkspaceResources:
        """同步采用准备资源并移交旧资源的清理责任。"""
        ...

    def replace(self, workspace_root: WorkspaceRoot) -> None:
        """切换工作区并安排旧编码资源回收。"""
        ...

    async def close(self) -> None:
        """关闭当前工作区及其共享进程能力。"""
        ...


class WorkspaceRuntimeFactory(typing.Protocol):
    """定义创建工作区运行时的组合端口。"""

    def __call__(
        self,
        workspace_root: WorkspaceRoot,
        *,
        application_layout: object | None = None,
        process_capability: ProcessCapability | None = None,
        interactive_process_capability: InteractiveProcessCapability | None = None,
        network_access: NetworkAccess = "restricted",
        network_policy: NetworkPolicyPort | None = None,
        network_blocked_handler_factory: NetworkBlockedHandlerFactory | None = None,
    ) -> WorkspaceRuntime:
        ...


if __name__ == '__main__':
    pass
