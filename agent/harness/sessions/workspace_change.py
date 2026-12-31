# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from collections.abc import Callable

from agent.harness.mcp.owner import McpRuntimeOwner


class WorkspaceChange:
    """持有待发布的配置，原会话结束后一次性切换工作区。"""

    def __init__(
        self,
        *,
        publish: Callable[[], None],
        external_mcp: McpRuntimeOwner,
    ) -> None:
        """保存已校验的配置发布回调与扩展选择。"""
        self._publish = publish
        self._external_mcp = external_mcp
        self._committed = False

    def commit(self) -> None:
        """同步发布配置并清空旧工作区的服务选择。"""
        if self._committed:
            raise RuntimeError("workspace change is no longer pending")
        self._publish()
        self._external_mcp.reset()
        self._committed = True


if __name__ == '__main__':
    pass
