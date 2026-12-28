# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from datetime import timedelta

from mcp import types as mcp_types
from mcp.shared.session import ProgressFnT

from agent.ports import (
    McpSessionPort,
    ToolRegistryPort,
)

if typing.TYPE_CHECKING:
    from agent.application.turns.context import TurnContext


class CompositeToolSession(McpSessionPort):
    """合并本地扩展和业务服务，按实际连接确定工具来源。"""

    def __init__(
        self,
        service_session: McpSessionPort | None = None,
        client_registry: ToolRegistryPort | None = None,
    ) -> None:
        """保存当前工具目录使用的会话和本地注册表。"""
        self.service_session = service_session
        self.client_registry = client_registry

    async def list_tools(self) -> mcp_types.ListToolsResult:
        """返回全部可用工具合并后的工具列表。"""
        client_names: set[str] = set()
        tools: list[mcp_types.Tool] = []

        if self.client_registry is not None:
            client_result = self.client_registry.list_tools()
            tools.extend(client_result.tools)
            client_names.update(tool.name for tool in client_result.tools)

        if self.service_session is not None:
            local_result = await self.service_session.list_tools()

            for tool in local_result.tools:
                if tool.name in client_names or tool.name.startswith("mcp__"):
                    continue
                # 来源决定模式过滤和审批路径，不能由服务提供的元数据声明。
                meta = {
                    key: value for key, value in (tool.meta or {}).items()
                    if key not in {"client_builtin", "external", "server"}
                }
                tools.append(tool.model_copy(update={"meta": {**meta, "service": True}}))

        return mcp_types.ListToolsResult(tools=tools)

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, typing.Any] | None = None,
        read_timeout_seconds: timedelta | None = None,
        progress_callback: ProgressFnT | None = None,
        *,
        meta: dict[str, typing.Any] | None = None,
        args: dict[str, typing.Any] | None = None,
        call_id: str | None = None,
        turn_context: "TurnContext | None" = None,
        pref_config: typing.Mapping[str, typing.Any] | None = None
    ) -> mcp_types.CallToolResult:
        """根据工具名称选择业务服务或本地扩展执行调用。"""
        payload = arguments if args is None else args

        if self.client_registry is not None and self.client_registry.has_tool(name):
            return await self.client_registry.call_tool(
                self,
                name,
                payload,
                read_timeout_seconds=read_timeout_seconds,
                progress_callback=progress_callback,
                meta=meta,
                call_id=call_id,
                turn_context=turn_context,
                pref_config=pref_config,
            )

        if name.startswith("mcp__"):
            raise KeyError("外接 MCP 工具仅由内核调用")

        if self.service_session is not None:
            return await self.service_session.call_tool(
                name,
                payload,
                read_timeout_seconds=read_timeout_seconds,
                progress_callback=progress_callback,
                meta=meta
            )

        raise KeyError(f"unknown tool: {name}")


if __name__ == '__main__':
    pass
