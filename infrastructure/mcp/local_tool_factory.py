# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import sys

from agent.application.config.settings import FeatureSettings
from agent.application.tools.computer import computer_tools
from agent.application.tools.definitions import ClientTool
from agent.application.tools.javascript import javascript_tools
from agent.application.tools.media import media_tools
from agent.application.tools.processes import process_tools
from agent.ports import desktop_contract as wire
from agent.ports.approvals import ApprovalCoordinatorPort
from agent.ports.desktop import DesktopExecutionPort
from agent.ports.javascript import JavaScriptExecutionPort
from agent.ports.media import ImageReaderPort
from agent.ports.workspace import (
    ExecutionPolicy,
    WorkspaceCodingPort,
)
from infrastructure.mcp.local_tool_registry import ToolRegistry


def build_client_tool_registry(
    coding: WorkspaceCodingPort,
    *,
    javascript: JavaScriptExecutionPort,
    image_reader: ImageReaderPort,
    desktop: DesktopExecutionPort | None = None,
    execution_policy: ExecutionPolicy | None = None,
    approval_coordinator: ApprovalCoordinatorPort | None = None,
    features: FeatureSettings | None = None,
) -> ToolRegistry:
    """注册宿主扩展，仅在脚本环境启用时提供嵌套进程与图片工具。"""
    settings = features or FeatureSettings()
    tools: list[ClientTool] = []
    if settings.js_repl and javascript.can_start:
        tools.extend(javascript_tools(
            javascript,
            computer_enabled=settings.computer,
            approval_coordinator=approval_coordinator,
            execution_policy=execution_policy,
        ))
        tools.extend(process_tools(
            coding, exec_permission_approvals_enabled=settings.exec_permission_approvals,
        ))
        tools.extend(media_tools(image_reader))
    if settings.computer:
        if desktop is None:
            raise ValueError("Enabled computer tool requires a desktop executor")
        tools.extend(computer_tools(
            desktop, approval_coordinator=approval_coordinator,
            allowed_keys=wire.KEYS if sys.platform == "win32" else wire.MACOS_KEYS,
        ))
    return ToolRegistry(tools)


if __name__ == '__main__':
    pass
