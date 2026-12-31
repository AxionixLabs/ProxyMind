# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import time
import typing

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import (
    ContentBlock,
    Tool,
)
from pydantic import JsonValue

from sidecars.helix.mcp_hub.hub_manage import DeviceManage
from sidecars.helix.utilities.runtime import (
    AppContext,
    Idle,
)


def _allowed(tool: Tool, profile: str) -> bool:
    """仅开放当前授权范围内、显式可见的本地工具。"""
    meta = tool.meta
    if not meta or meta.get("hidden") is not False:
        return False
    domain, group = meta.get("domain"), meta.get("class")
    if domain == "common" and group in ("runtime", "inspect"):
        return True
    if profile == "api":
        return (domain, group) in (("bench", "nexus"), ("common", "security"))
    return profile == "app" and (
        domain == "device"
        or (domain == "bench" and group in ("framix", "memrix"))
        or (domain == "media" and group in ("audio", "scrcpy"))
    )


class ProfiledMCP(FastMCP):
    """每个 MCP 会话使用首次握手的授权，目录和调用均在服务端复核。"""

    async def list_tools(self) -> list[Tool]:
        """拒绝未授权、探测或已过期的连接读取工具定义。"""
        token = get_access_token()
        if not token or not token.claims or not token.expires_at or token.expires_at <= time.time():
            return []
        profile = token.claims.get("profile")
        if profile not in ("app", "api"):
            return []
        return [tool for tool in await super().list_tools() if _allowed(tool, profile)]

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, JsonValue],
    ) -> typing.Sequence[ContentBlock] | dict[str, JsonValue]:
        """直接调用也必须通过当前目录检查，不能依赖调用方曾经列过工具。"""
        if not any(tool.name == name for tool in await self.list_tools()):
            raise ToolError("Tool unavailable for this session")
        return await super().call_tool(name, arguments)


def register_automator_tools(mcp: FastMCP, manage: DeviceManage, idle: Idle, ctx: AppContext) -> None:
    from sidecars.helix.mcp_tools.automator import ctl_app
    from sidecars.helix.mcp_tools.automator import ctl_file
    from sidecars.helix.mcp_tools.automator import ctl_info
    from sidecars.helix.mcp_tools.automator import ctl_keyevent
    from sidecars.helix.mcp_tools.automator import ctl_monkey
    from sidecars.helix.mcp_tools.automator import ctl_system
    from sidecars.helix.mcp_tools.automator import ctl_ui

    ctl_app.bind(mcp, manage, ctx)
    ctl_file.bind(mcp, manage, ctx)
    ctl_info.bind(mcp, manage, ctx)
    ctl_keyevent.bind(mcp, manage, ctx)
    ctl_monkey.bind(mcp, manage, idle, ctx)
    ctl_system.bind(mcp, manage, ctx)
    ctl_ui.bind(mcp, manage, idle, ctx)


def register_bench_tools(mcp: FastMCP, idle: Idle, ctx: AppContext) -> None:
    from sidecars.helix.mcp_tools.bench import bench_framix
    from sidecars.helix.mcp_tools.bench import bench_memrix
    from sidecars.helix.mcp_tools.bench import bench_nexus

    bench_framix.bind(mcp, idle, ctx)
    bench_memrix.bind(mcp, idle, ctx)
    bench_nexus.bind(mcp, idle, ctx)


def register_common_tools(mcp: FastMCP, idle: Idle, ctx: AppContext) -> None:
    from sidecars.helix.mcp_tools.common import inspect
    from sidecars.helix.mcp_tools.common import runtime
    from sidecars.helix.mcp_tools.common import security

    inspect.bind(mcp, idle, ctx)
    runtime.bind(mcp, idle, ctx)
    security.bind(mcp, ctx)


def register_media_tools(mcp: FastMCP, manage: DeviceManage, idle: Idle, ctx: AppContext) -> None:
    from sidecars.helix.mcp_tools.media import audio
    from sidecars.helix.mcp_tools.media import screen

    audio.bind(mcp, idle, ctx)
    screen.bind(mcp, manage, idle)


def register_all_tools(mcp: FastMCP, manage: DeviceManage, idle: Idle, ctx: AppContext) -> None:
    """注册服务工具，外部程序由具体操作按需检查。"""
    register_automator_tools(mcp, manage, idle, ctx)
    register_bench_tools(mcp, idle, ctx)
    register_common_tools(mcp, idle, ctx)
    register_media_tools(mcp, manage, idle, ctx)


if __name__ == '__main__':
    pass
