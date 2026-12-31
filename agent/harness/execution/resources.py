# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import copy
import time
import typing
from collections.abc import Callable

from agent.domain.tool_policy import ToolFilterMode
from agent.harness.mcp.owner import McpRuntimeOwner
from agent.ports import McpConfigReader
from observability import observe

__all__ = ("ExecutionResources",)


def _normalize_tool_profile(value: str) -> ToolFilterMode:
    """校验并返回服务工具档位。"""
    if value == "app":
        return "app"
    if value == "api":
        return "api"
    raise ValueError(f"Invalid local tool profile: {value}")


class ExecutionResources:
    """持有本地服务授权范围及内核投影的 MCP 菜单状态。"""

    def __init__(
        self, *, mcp_config: McpConfigReader | None = None,
        issue_token: Callable[[ToolFilterMode], str] | None = None,
    ) -> None:
        """不创建工具连接，服务链接仅对后续本地轮次生效。"""
        self.external_mcp = McpRuntimeOwner(mcp_config)
        self._issue_token = issue_token
        self._token: str | None = None
        self._issued_at = 0.0
        self._service_tool_profile: ToolFilterMode | None = None
        self._service_exec_env: dict[str, typing.Any] | None = None

    def link_service(
        self,
        exec_env: dict[str, typing.Any] | None = None,
        *,
        tool_profile: ToolFilterMode = "app",
    ) -> None:
        """把已就绪的本地服务链接到后续工具会话。"""
        normalized = _normalize_tool_profile(tool_profile)
        self._select_profile(normalized)
        self._service_exec_env = (
            copy.deepcopy(exec_env)
            if isinstance(exec_env, dict)
            else None
        )
        observe(
            "tool_service.linked",
            tool_profile=normalized,
            exec_env=bool(self._service_exec_env),
        )

    def set_service_tool_profile(self, tool_profile: ToolFilterMode) -> None:
        """切换已经链接的本地服务工具档位。"""
        if not self.is_service_linked():
            raise RuntimeError("Local MCP is not linked")
        normalized = _normalize_tool_profile(tool_profile)
        if normalized != self._service_tool_profile:
            self._select_profile(normalized)
        observe("tool_service.tool_profile.changed", tool_profile=normalized)

    def unlink_service(self) -> None:
        """解除本地服务与工具会话的链接，但不停止服务进程。"""
        was_linked = self.is_service_linked()
        if was_linked:
            self._select_profile(None)
        self._service_exec_env = None
        if was_linked:
            observe("tool_service.unlinked")

    def _select_profile(self, profile: ToolFilterMode | None) -> None:
        """变更链接时废弃上次凭据与工具目录，活动轮次保留自己的快照。"""
        self._service_tool_profile = profile
        self._token = None
        self.external_mcp.invalidate_service("helix")

    def service_token(self) -> str | None:
        """按本次链接复用一小时凭据，在新轮次开始前预留半小时工具执行窗口。"""
        profile = self._service_tool_profile
        if profile is None:
            return None
        now = time.time()
        if not self._token or not 0 <= now - self._issued_at < 1800:
            if self._issue_token is None:
                raise RuntimeError("缺少本地工具服务认证")
            self._token = self._issue_token(profile)
            self._issued_at = now
        return self._token

    def is_service_linked(self) -> bool:
        """返回本地服务是否已链接到工具会话。"""
        return self._service_tool_profile is not None

    def tool_profile_for_turn(self) -> ToolFilterMode | None:
        """返回后续 Turn 使用的本地服务工具档位。"""
        return self._service_tool_profile

    def service_exec_env_snapshot(self) -> dict[str, typing.Any] | None:
        """返回本地服务执行环境的独立快照。"""
        environment = self._service_exec_env
        if environment is None:
            return None
        return copy.deepcopy(environment)

    async def close(self) -> None:
        """清除菜单状态，并清除非持久服务链接状态。"""
        self.unlink_service()
        self.external_mcp.reset()


if __name__ == '__main__':
    pass
