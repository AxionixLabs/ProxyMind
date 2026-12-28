# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import functools
import typing
from pathlib import Path

from agent.application.services import (
    ClientToolRegistryBuilder,
    RuntimeServices,
    SubscriptionRuntimeBuilder,
)
from agent.application.tools.execution import ToolExecutionAdapter
from agent.application.turns.commands import TurnApplication
from agent.capabilities import (
    LocalEnvironmentSnapshotCapability,
    LocalProcessCapability,
)
from agent.harness.sessions.owner import SessionRuntimeOwner
from agent.ports import (
    InteractiveProcessCapability,
    TurnExecutorResult,
)
from agent.ports import EnvironmentSnapshotCapability
from agent.ports.persistence import ExecutionJournal
from agent.ports import (
    HookRegistryFactory,
    McpRuntimeBuilder,
    ToolRuntimeBuilder,
)
from agent.ports.workspace import WorkspaceRuntimeFactory
from agent.stores import (
    LocalEffectJournal,
    SQLiteRunStore,
)

ResultValue = typing.TypeVar("ResultValue", bound=TurnExecutorResult)

def open_turn_application(
    db_path: str | Path,
) -> TurnApplication[ResultValue]:
    """使用 Agent Harness 专用 SQLite store 组合主动 Turn 应用入口。"""
    return TurnApplication(
        SQLiteRunStore(db_path),
        runtime_factory=SessionRuntimeOwner,
    )


def open_effect_journal(db_path: str | Path, *, cid: str, sid: str) -> ExecutionJournal:
    """使用同一 SQLite 文件组合本地效果和工具结果的持久端口。"""
    return LocalEffectJournal(db_path, cid=cid, sid=sid)


def open_environment_capability() -> EnvironmentSnapshotCapability:
    """组合进程级本机环境快照能力。"""
    return LocalEnvironmentSnapshotCapability()


def open_process_capability() -> LocalProcessCapability:
    """组合标准库实现的本地进程能力。"""
    return LocalProcessCapability()


def create_runtime_services(
    *,
    effect_journal_path: str | Path,
    create_hook_registry: HookRegistryFactory,
    create_client_tool_registry: ClientToolRegistryBuilder,
    create_tool_runtime: ToolRuntimeBuilder,
    tool_execution: ToolExecutionAdapter,
    create_mcp_runtime: McpRuntimeBuilder | None = None,
    create_subscription_runtime: SubscriptionRuntimeBuilder | None = None,
    create_workspace_runtime: WorkspaceRuntimeFactory | None = None,
    interactive_process_capability: InteractiveProcessCapability | None = None,
) -> RuntimeServices:
    """创建供单个进程入口共享的 Agent Harness 依赖。"""
    return RuntimeServices(
        environment_capability=open_environment_capability(),
        create_turn_application=open_turn_application,
        create_effect_journal=functools.partial(
            open_effect_journal,
            effect_journal_path,
        ),
        tool_execution=tool_execution,
        create_hook_registry=create_hook_registry,
        create_client_tool_registry=create_client_tool_registry,
        create_tool_runtime=create_tool_runtime,
        create_mcp_runtime=create_mcp_runtime,
        create_subscription_runtime=create_subscription_runtime,
        create_workspace_runtime=create_workspace_runtime,
        process_capability=open_process_capability(),
        interactive_process_capability=interactive_process_capability,
    )


if __name__ == '__main__':
    pass
