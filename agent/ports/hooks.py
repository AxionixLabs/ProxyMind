# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import (
    Iterable,
)
from pathlib import Path

from agent.domain.hooks import (
    HookDefinitionConfig,
)

if typing.TYPE_CHECKING:
    from agent.application.hooks.catalog import HookCatalogSnapshot
    from agent.domain.hooks import HookStateTable


class HookManagementPort(typing.Protocol):
    """定义前端管理 Hook 清单和用户状态所需的应用边界。"""

    def inspect(
        self,
        *,
        workspace: Path | None = None,
    ) -> "HookCatalogSnapshot":
        """返回指定工作区的实时 Hook 清单。"""
        ...

    def trust(
        self,
        hook_key: str,
        *,
        expected_content_hash: str,
        workspace: Path | None = None,
    ) -> "HookCatalogSnapshot":
        """信任指定 Hook 的当前内容。"""
        ...

    def trust_many(
        self,
        hooks: Iterable[tuple[str, str]],
        *,
        workspace: Path | None = None,
    ) -> "HookCatalogSnapshot":
        """批量信任已经核对内容哈希的 Hook。"""
        ...

    def set_enabled(
        self,
        hook_key: str,
        *,
        expected_content_hash: str,
        enabled: bool,
        workspace: Path | None = None,
    ) -> "HookCatalogSnapshot":
        """更新指定 Hook 的用户启用状态。"""
        ...


@typing.runtime_checkable
class HookRegistryPort(typing.Protocol):
    """定义 Hook 管理目录的组合端口。"""

    def startup_warnings(
        self,
        definitions: Iterable[HookDefinitionConfig],
        *,
        hook_states: "HookStateTable | None" = None,
        warnings: Iterable[str] = (),
    ) -> tuple[str, ...]:
        """返回启动阶段需要报告的 Hook 告警。"""
        ...

    def inspect(
        self,
        definitions: Iterable[HookDefinitionConfig],
        *,
        hook_states: "HookStateTable | None" = None,
        warnings: Iterable[str] = (),
        workspace: Path,
    ) -> "HookCatalogSnapshot":
        """返回指定工作区的 Hook 管理快照。"""
        ...


class HookRegistryFactory(typing.Protocol):
    """定义组合根创建 Hook registry 的工厂。"""

    def __call__(
        self,
        *,
        bypass_hook_trust: bool = False,
    ) -> HookRegistryPort:
        """创建绑定本进程资源的 Hook registry。"""
        ...


if __name__ == '__main__':
    pass
