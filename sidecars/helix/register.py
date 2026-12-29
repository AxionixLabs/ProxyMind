# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

from mcp.server.fastmcp import FastMCP

from sidecars.helix.mcp_hub.hub_manage import DeviceManage
from sidecars.helix.utilities.runtime import (
    AppContext,
    Idle,
)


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
