# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from pathlib import Path

from agent.application.services import RuntimeServices
from agent.application.turns.commands import TurnApplication
from agent.capabilities import LocalEnvironmentSnapshotCapability
from agent.harness.sessions.owner import SessionRuntimeOwner
from agent.ports import (
    EnvironmentSnapshotCapability,
    HookRegistryFactory,
    TurnExecutorResult,
)
from agent.stores import SQLiteRunStore

ResultValue = typing.TypeVar("ResultValue", bound=TurnExecutorResult)


def open_turn_application(
    db_path: str | Path,
) -> TurnApplication[ResultValue]:
    """使用 Agent Harness 专用 SQLite store 组合主动 Turn 应用入口。"""
    return TurnApplication(
        SQLiteRunStore(db_path),
        runtime_factory=SessionRuntimeOwner,
    )


def open_environment_capability() -> EnvironmentSnapshotCapability:
    """组合进程级本机环境快照能力。"""
    return LocalEnvironmentSnapshotCapability()


def create_runtime_services(
    *,
    create_hook_registry: HookRegistryFactory,
) -> RuntimeServices:
    """创建供单个进程入口共享的 Agent Harness 依赖。"""
    return RuntimeServices(
        environment_capability=open_environment_capability(),
        create_turn_application=open_turn_application,
        create_hook_registry=create_hook_registry,
    )


if __name__ == '__main__':
    pass
