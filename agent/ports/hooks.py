# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import (
    Awaitable,
    Callable,
    Iterable,
)
from pathlib import Path

from agent.domain.hooks import (
    HookDefinitionConfig,
)

if typing.TYPE_CHECKING:
    from agent.application.turns.context import TurnContext
    from agent.application.hooks.context import HookExecutionContext
    from agent.application.hooks.catalog import HookCatalogSnapshot
    from agent.application.hooks.models import (
        HookDispatchResult,
        HookEventRequest,
        HookRunSummary,
    )
    from agent.domain.hooks import HookEventName
    from agent.domain.hooks import HookStateTable

HookSessionCleanup: typing.TypeAlias = Callable[[str], Awaitable[None]]
HookResourceClose: typing.TypeAlias = Callable[[], Awaitable[None]]


class HookAsyncTaskOwnerPort(typing.Protocol):
    """定义异步 Hook 任务的提交与关闭所有权。"""

    def submit(
        self,
        awaitable: typing.Coroutine[typing.Any, typing.Any, typing.Any],
        *,
        name: str,
    ) -> bool:
        """提交一个受并发限制的后台 Hook。"""
        ...

    async def close(self) -> None:
        """停止新任务，取消已提交任务并等待其清理完成。"""
        ...


class DeferredCommandHook(typing.Protocol):
    """定义持续命令 Hook 暂存记录的只读调用字段。"""

    invocation: "ToolInvocation"


@typing.runtime_checkable
class CommandHookSessionPort(typing.Protocol):
    """定义跨工具调用保存持续命令 Hook 的会话端口。"""

    def defer(
        self,
        session_id: str,
        *,
        invocation: "ToolInvocation",
    ) -> None:
        """暂存持续命令的原始调用。"""
        ...

    def take(self, session_id: str) -> DeferredCommandHook | None:
        """取出并移除指定进程会话的待完成 Hook。"""
        ...


class HookCommandResult(typing.Protocol):
    """定义命令 Hook 执行器返回的已校验结果字段。"""

    data: dict[str, typing.Any]
    stderr: str
    business_block: bool
    block_reason: str


class HookCommandRunner(typing.Protocol):
    """定义 Hook runtime 调用本地命令执行器的端口。"""

    async def execute(
        self,
        definition: HookDefinitionConfig,
        payload: dict[str, typing.Any],
    ) -> HookCommandResult:
        """执行命令并返回已解析的 Hook 输出。"""
        ...


class HookMcpResult(typing.Protocol):
    """定义 MCP Hook 适配器返回的已校验结果字段。"""

    data: dict[str, typing.Any]
    stderr: str


@typing.runtime_checkable
class HookMcpRunner(typing.Protocol):
    """定义 Hook runtime 调用现有 MCP 工具组的端口。"""

    async def execute(
        self,
        definition: HookDefinitionConfig,
        payload: dict[str, typing.Any],
    ) -> HookMcpResult:
        """调用指定 MCP Hook 工具并返回已解析输出。"""
        ...


@typing.runtime_checkable
class HookMcpRunnerBinder(typing.Protocol):
    """定义组合根向 Hook Registry 注入 MCP 适配器的边界。"""

    def bind_mcp_runner(self, runner: HookMcpRunner) -> None:
        """绑定与现有 MCP owner 共享连接的 Hook 适配器。"""
        ...


class HookContextSpiller(typing.Protocol):
    """定义 Hook 输出超限时写入会话临时文件的端口。"""

    async def spill_context(
        self,
        text: str,
        *,
        session_id: str,
        channel: str = "additional-context",
        preview_chars: int | None = None,
    ) -> str:
        """写入完整上下文并返回可交给模型的恢复摘要。"""
        ...


class HookStatusPort(typing.Protocol):
    """定义 Hook 执行状态的展示回调端口。"""

    async def started(self, run: "HookRunSummary") -> None:
        """发布一个 Hook 命令已经开始。"""
        ...

    async def completed(self, run: "HookRunSummary") -> None:
        """发布一个 Hook 命令已经完成。"""
        ...


class HookDispatcherPort(typing.Protocol):
    """定义固定执行作用域使用的 Hook 分发端口。"""

    def has_matching(self, event: str, match_value: str = "") -> bool:
        """判断指定事件是否存在匹配 Hook。"""
        ...

    async def dispatch(
        self,
        request: "HookEventRequest",
    ) -> "HookDispatchResult":
        """分发一次生命周期事件。"""
        ...

    def with_default_status_port(
        self,
        status_port: HookStatusPort,
    ) -> "HookDispatcherPort":
        """在尚未绑定展示端时返回带状态端口的分发器。"""
        ...


@typing.runtime_checkable
class HookExecutionScopePort(typing.Protocol):
    """定义 TurnExecution 校验固定 Hook 作用域所需的最小端口。"""

    context: "HookExecutionContext"
    dispatcher: HookDispatcherPort

    def has_matching(self, event: "HookEventName", match_value: str = "") -> bool:
        """判断当前作用域是否存在匹配 Hook。"""
        ...

    async def dispatch(
        self,
        event: "HookEventName",
        *,
        payload: dict[str, typing.Any] | None = None,
        match_value: str = "",
        diagnostics: dict[str, typing.Any] | None = None,
    ) -> "HookDispatchResult":
        """合并公共上下文并分发一次生命周期事件。"""
        ...

    def require_turn(self, turn: "TurnContext") -> None:
        """验证模型轮次属于当前固定作用域。"""
        ...


class HookScopeProviderPort(typing.Protocol):
    """定义宿主按执行上下文创建固定 Hook 作用域的边界。"""

    def hook_scope(
        self,
        context: "HookExecutionContext",
    ) -> HookExecutionScopePort:
        """创建绑定当前执行上下文的 Hook 作用域。"""
        ...


class HookManagementPort(typing.Protocol):
    """定义前端管理 Hook 清单和用户状态所需的应用边界。"""

    def inspect(
        self,
        *,
        workspace: Path | None = None,
    ) -> "HookCatalogSnapshot":
        """返回指定工作区的实时 Hook 清单。"""
        ...

    def trust(
        self,
        hook_key: str,
        *,
        expected_content_hash: str,
        workspace: Path | None = None,
    ) -> "HookCatalogSnapshot":
        """信任指定 Hook 的当前内容。"""
        ...

    def trust_many(
        self,
        hooks: Iterable[tuple[str, str]],
        *,
        workspace: Path | None = None,
    ) -> "HookCatalogSnapshot":
        """批量信任已经核对内容哈希的 Hook。"""
        ...

    def set_enabled(
        self,
        hook_key: str,
        *,
        expected_content_hash: str,
        enabled: bool,
        workspace: Path | None = None,
    ) -> "HookCatalogSnapshot":
        """更新指定 Hook 的用户启用状态。"""
        ...


@typing.runtime_checkable
class HookRegistryPort(typing.Protocol):
    """定义 Hook 发现、构建和资源关闭的组合端口。"""

    def startup_warnings(
        self,
        definitions: Iterable[HookDefinitionConfig],
        *,
        hook_states: "HookStateTable | None" = None,
        warnings: Iterable[str] = (),
    ) -> tuple[str, ...]:
        """返回启动阶段需要报告的 Hook 告警。"""
        ...

    def build(
        self,
        definitions: Iterable[HookDefinitionConfig],
        *,
        hook_states: "HookStateTable | None" = None,
        warnings: Iterable[str] = (),
        status_port: HookStatusPort | None = None,
    ) -> HookDispatcherPort:
        """按当前信任状态构建一个独立 Hook 分发器。"""
        ...

    def inspect(
        self,
        definitions: Iterable[HookDefinitionConfig],
        *,
        hook_states: "HookStateTable | None" = None,
        warnings: Iterable[str] = (),
        workspace: Path,
    ) -> "HookCatalogSnapshot":
        """返回指定工作区的 Hook 管理快照。"""
        ...

    async def cleanup_session(self, session_id: str) -> None:
        """清理指定会话产生的 Hook 临时输出。"""
        ...

    async def close(self) -> None:
        """关闭 Hook 执行器持有的资源。"""
        ...


class HookRegistryFactory(typing.Protocol):
    """定义组合根创建 Hook registry 的工厂。"""

    def __call__(
        self,
        *,
        bypass_hook_trust: bool = False,
    ) -> HookRegistryPort:
        """创建绑定本进程资源的 Hook registry。"""
        ...


if __name__ == '__main__':
    pass
