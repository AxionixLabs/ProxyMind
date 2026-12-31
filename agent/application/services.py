# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agent.ports import (
    EffectJournalFactory,
    EnvironmentSnapshotCapability,
    ToolServiceCapability,
    HookRegistryFactory,
    InteractiveProcessCapability,
    ProcessCapability,
    ToolRuntimeBuilder,
)
from agent.ports.workspace import WorkspaceRuntimeFactory
from .tools.execution import ToolExecutionAdapter
from .turns.commands import TurnApplication

TurnApplicationFactory: typing.TypeAlias = Callable[
    [str | Path],
    TurnApplication[typing.Any],
]


@dataclass(frozen=True, slots=True)
class RuntimeServices:
    """声明进程级运行能力及其短生命周期应用对象工厂。

    进程组合根只创建一个实例并注入全部入站适配器；实现方必须返回绑定到给定
    路径的新 application 或 journal，不得在 application 层读取环境或选择实现。
    """

    environment_capability: EnvironmentSnapshotCapability
    create_turn_application: TurnApplicationFactory
    create_effect_journal: EffectJournalFactory
    tool_execution: ToolExecutionAdapter
    create_hook_registry: HookRegistryFactory
    create_tool_runtime: ToolRuntimeBuilder
    create_workspace_runtime: WorkspaceRuntimeFactory | None = None
    process_capability: ProcessCapability | None = None
    interactive_process_capability: InteractiveProcessCapability | None = None
    tool_service_capability: ToolServiceCapability | None = None

    def __post_init__(self) -> None:
        """拒绝缺失能力，确保组合错误在启动边界暴露。"""
        if not isinstance(
            self.environment_capability,
            EnvironmentSnapshotCapability,
        ):
            raise TypeError(
                "environment capability does not implement "
                "EnvironmentSnapshotCapability"
            )
        if not callable(self.create_turn_application):
            raise TypeError("turn application factory must be callable")
        if not callable(self.create_effect_journal):
            raise TypeError("effect journal factory must be callable")
        if not isinstance(self.tool_execution, ToolExecutionAdapter):
            raise TypeError("tool execution adapter is invalid")
        if not callable(self.create_hook_registry):
            raise TypeError("hook registry factory must be callable")
        if not callable(self.create_tool_runtime):
            raise TypeError("tool runtime factory must be callable")
        if (
            self.create_workspace_runtime is not None
            and not callable(self.create_workspace_runtime)
        ):
            raise TypeError("workspace runtime factory must be callable")
        if (
            self.process_capability is not None
            and not isinstance(self.process_capability, ProcessCapability)
        ):
            raise TypeError("process capability is invalid")
        if (
            self.interactive_process_capability is not None
            and not isinstance(
                self.interactive_process_capability,
                InteractiveProcessCapability,
            )
        ):
            raise TypeError("interactive process capability is invalid")
        if (
            self.tool_service_capability is not None
            and not isinstance(self.tool_service_capability, ToolServiceCapability)
        ):
            raise TypeError("Tool service capability is invalid")


if __name__ == '__main__':
    pass
