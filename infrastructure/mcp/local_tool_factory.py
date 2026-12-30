# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import sys

from agent.application.config.settings import FeatureSettings
from agent.application.tools.computer import desktop_handler
from agent.application.tools.definitions import ClientTool
from agent.application.tools.javascript import javascript_tools
from agent.ports import desktop_contract as wire
from agent.ports.approvals import ApprovalCoordinatorPort
from agent.ports.desktop import DesktopExecutionPort
from agent.ports.javascript import JavaScriptExecutionPort
from infrastructure.mcp.local_tool_registry import ToolRegistry


def build_client_tool_registry(
    *,
    javascript: JavaScriptExecutionPort,
    desktop: DesktopExecutionPort | None = None,
    approval_coordinator: ApprovalCoordinatorPort | None = None,
    features: FeatureSettings | None = None,
) -> ToolRegistry:
    """仅在脚本环境可用时装配 REPL 及其嵌套能力。"""
    settings = features or FeatureSettings()
    tools: list[ClientTool] = []
    if settings.js_repl and javascript.can_start:
        handler = None
        if settings.computer:
            if desktop is None:
                raise ValueError("Enabled computer tool requires a desktop executor")
            handler = desktop_handler(
                desktop, approval_coordinator=approval_coordinator,
                allowed_keys=wire.KEYS if sys.platform == "win32" else wire.MACOS_KEYS,
            )
        tools.extend(javascript_tools(javascript, desktop=handler))
    return ToolRegistry(tools)


if __name__ == '__main__':
    pass
