# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agent.ports import (
    EnvironmentSnapshotCapability,
    ToolServiceCapability,
    HookRegistryFactory,
)
from .turns.commands import TurnApplication

TurnApplicationFactory: typing.TypeAlias = Callable[
    [str | Path],
    TurnApplication[typing.Any],
]


@dataclass(frozen=True, slots=True)
class RuntimeServices:
    """声明进程级运行能力及其短生命周期应用对象工厂。

    进程组合根只创建一个实例并注入全部入站适配器；实现方必须返回绑定到给定
    路径的新应用实例，不得在 application 层读取环境或选择实现。
    """

    environment_capability: EnvironmentSnapshotCapability
    create_turn_application: TurnApplicationFactory
    create_hook_registry: HookRegistryFactory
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
        if not callable(self.create_hook_registry):
            raise TypeError("hook registry factory must be callable")
        if (
            self.tool_service_capability is not None
            and not isinstance(self.tool_service_capability, ToolServiceCapability)
        ):
            raise TypeError("Tool service capability is invalid")


if __name__ == '__main__':
    pass
