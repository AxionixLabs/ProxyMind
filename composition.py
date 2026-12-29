# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from pathlib import Path

from agent.adapters.protocol.native_agents import NativeAgents
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_file_search import NativeFileSearch
from agent.adapters.protocol.native_sessions import NativeSessions
from agent.adapters.protocol.native_tasks import NativeTasks
from agent.adapters.protocol.native_terminals import NativeTerminals
from agent.application import RuntimeServices
from agent.application.services import SubscriptionRuntimeBuilder
from agent.application.approvals.coordinator import ApprovalCoordinator
from agent.application.approvals.legacy import DomainApprovalCoordinator
from agent.application.approvals.network import NetworkApprovalService
from agent.application.approvals.presenter import ApprovalPresenterPort
from agent.application.config.settings import (
    AgentSettings,
    FeatureSettings,
)
from agent.application.config.skills import (
    SkillCatalogReceiver,
    SkillSpec,
)
from agent.application.turns.foreground import ApplicationTurnForegroundLifecycle
from agent.domain.approvals import ManagedNetworkRule
from agent.domain.hooks import HookDefinitionConfig
from agent.protocol.json_value import ThawedJsonValue
from agent.domain.policies import PermissionSettings
from agent.harness.execution.resources import ExecutionResources
from agent.harness.process_resources import ProcessResourceOwner
from agent.harness.sessions.root import RootConversationSession
from agent.harness.subscription.owner import SubscriptionRuntimeOwner
from agent.harness.sessions.workspace_change import WorkspaceChange
from agent.ports import (
    AttachmentStatePort,
    FrontendActivityPort,
    FrontendPort,
    HookRegistryPort,
    JavaScriptExecutionPort,
    JavaScriptSessionLifecyclePort,
    ProcessLifecyclePort,
    ProcessResourcePort,
    SubscriptionHost,
    SubscriptionRuntime,
    TurnCompletionPresenterPort,
)
from agent.ports.desktop import (
    DesktopExecutionPort,
    DesktopSessionLifecyclePort,
)
from agent.ports.presentation import ApplicationView
from agent.stores.agents.graph import HistoricalAgentIndex
from agent.stores.effects.journal import LocalEffectJournal
from agent.stores.runs.store import SQLiteRunStore
from agent.stores.approvals.facts import SQLiteApprovalFactStore
from agent.stores.approvals.grants import InMemorySessionGrantStore
from agent.stores.sessions import (
    ConversationHistoryStore,
    normalize_workspace,
)
from agent.stores.sessions.deletion import SQLiteSessionDeletionStore
from infrastructure.config.hooks import HookManager
from infrastructure.config.layers import ConfigResolution
from infrastructure.config.paths import ApplicationLayout
from infrastructure.config.preferences import Preferences
from infrastructure.config.runtime_paths import (
    agent_graph_db_path,
    approval_fact_db_path,
    conversation_history_db_path,
    effect_journal_db_path,
    agent_runtime_db_path,
    state_home,
)
from infrastructure.config.session import ConfigSession
from infrastructure.config.settings_session import SettingsSession
from infrastructure.mcp.errors import redact_external_text
from infrastructure.persistence.conversation_history import LocalConversationHistory
from infrastructure.persistence.transcripts import ConversationTranscriptStore
from infrastructure.platform.network import StaticNetworkPolicy
from infrastructure.services.runtime_owner import ServiceRuntimeOwner
from infrastructure.services.configuration_host import ConfigServiceRuntime
from infrastructure.services.turn_environment import capture_turn_environment
from infrastructure.update.kernel import kernel_resolver
from observability import (
    observe,
    observe_exception,
)
from observability.reporting import RunReport

__all__ = ("ApplicationHost",)


def _unconfigured_subscription_runtime(
    _host: SubscriptionHost,
) -> SubscriptionRuntime:
    """返回明确配置错误，禁止入口隐式构造订阅实现。"""
    raise RuntimeError("本地执行模式未启用云端订阅")


def _bind_subscription_runtime(
    builder: SubscriptionRuntimeBuilder | None,
    runtime_services: RuntimeServices,
) -> typing.Callable[[SubscriptionHost], SubscriptionRuntime]:
    """把完整订阅组合器绑定为 Harness owner 所需的最小工厂。"""
    if builder is None:
        return _unconfigured_subscription_runtime

    def create(host: SubscriptionHost) -> SubscriptionRuntime:
        """使用当前进程服务创建订阅运行时。"""
        return builder(host, runtime_services)

    return create


def _observe_approval_snapshot_failure(
    error: BaseException,
    coordinator_id: str,
    revision: int,
) -> None:
    """把审批快照通知失败交给统一可观测边界。"""
    observe_exception(
        "approval.snapshot_notify_failed",
        error,
        level="WARNING",
        coordinator_id=coordinator_id,
        revision=revision,
    )


def _observe_resource_close_failure(
    resource: str,
    error: BaseException,
) -> None:
    """把进程资源关闭失败交给统一可观测边界。"""
    observe_exception(
        "runtime.close.failed",
        error,
        resource=resource,
    )


class ApplicationHost:
    """组合进程级协作者，并向各入口暴露职责化端口。

    本类只存在于组合边界，不拥有领域状态机。Session、工具、订阅、前端活动和资源
    关闭分别由对应 owner 持有；调用方不得通过本类添加同义生命周期 facade。
    """

    def __init__(
        self,
        *,
        workspace_root: str | Path | None,
        application_layout: ApplicationLayout | None,
        runtime_services: RuntimeServices,
        javascript_execution: JavaScriptExecutionPort,
        javascript_lifecycle: JavaScriptSessionLifecyclePort,
        desktop_execution: DesktopExecutionPort,
        desktop_lifecycle: DesktopSessionLifecyclePort,
        config_session: ConfigSession,
        configuration_service: ConfigServiceRuntime | None,
        preferences: Preferences,
        permissions: PermissionSettings,
        frontend: FrontendPort,
        lifecycle: ProcessLifecyclePort,
        activity: FrontendActivityPort,
        hook_registry: HookRegistryPort,
        report: RunReport,
        attachment_state: AttachmentStatePort,
        approval_presenter: ApprovalPresenterPort,
        turn_completion_presenter: TurnCompletionPresenterPort,
        hook_startup_warnings: tuple[str, ...] = (),
        agent_settings: AgentSettings | None = None,
        feature_settings: FeatureSettings | None = None,
    ) -> None:
        """使用组合根已经选择的具体能力建立唯一应用宿主。"""
        if not isinstance(runtime_services, RuntimeServices):
            raise TypeError("runtime services are required")
        if not isinstance(frontend, FrontendPort):
            raise TypeError("frontend is required")
        if not isinstance(lifecycle, ProcessLifecyclePort):
            raise TypeError("process lifecycle is required")
        if not isinstance(activity, FrontendActivityPort):
            raise TypeError("frontend activity is required")
        if not isinstance(hook_registry, HookRegistryPort):
            raise TypeError("hook registry is required")
        if not isinstance(permissions, PermissionSettings):
            raise TypeError("permission settings are required")

        self.history_workspace = normalize_workspace(workspace_root or Path.cwd())
        self.application_layout = application_layout
        self.runtime_services = runtime_services
        self.javascript_execution = javascript_execution
        self.javascript_lifecycle = javascript_lifecycle
        self.desktop_execution = desktop_execution
        self.desktop_lifecycle = desktop_lifecycle
        self.frontend = frontend
        self.lifecycle = lifecycle
        self.activity = activity
        self.report = report
        self.attach = attachment_state
        self.hook_startup_warnings = tuple(hook_startup_warnings)
        self.features = feature_settings or FeatureSettings()
        self.agent_settings = agent_settings or AgentSettings()

        self.settings = SettingsSession(
            config_session,
            preferences,
            permissions,
        )
        self.configuration_service = configuration_service

        self.hooks = HookManager(
            self.settings.config,
            hook_registry,
            workspace=lambda: self.history_workspace,
        )
        self.turn_foreground_lifecycle = ApplicationTurnForegroundLifecycle(
            self.frontend,
            self.activity,
            self.lifecycle,
            turn_completion_presenter,
        )

        history_store = ConversationHistoryStore(conversation_history_db_path())
        transcripts = ConversationTranscriptStore()
        legacy_approval_coordinator = ApprovalCoordinator(
            approval_presenter,
            snapshot_error_handler=_observe_approval_snapshot_failure,
        )
        self.elicitation = legacy_approval_coordinator if legacy_approval_coordinator.elicitation_supported else None
        grants = InMemorySessionGrantStore()
        self.approval_coordinator = DomainApprovalCoordinator(
            legacy_approval_coordinator,
            fact_store=SQLiteApprovalFactStore(approval_fact_db_path()),
            grant_store=grants,
        )

        network_policy = StaticNetworkPolicy()
        network_service_holder: dict[str, NetworkApprovalService] = {}

        def network_blocked_handler_factory(
            session_id: str,
            run_id: str,
            environment_id: str,
            execution_id: str,
        ):
            """为受管进程创建绑定审批服务的网络阻断回调。"""
            service = network_service_holder.get("service")
            if service is None:
                return None
            try:
                return service.handler(
                    session_id=session_id,
                    run_id=run_id,
                    environment_id=environment_id,
                    execution_id=execution_id,
                )
            except ValueError:
                return None

        async def persist_network_rule(rule: ManagedNetworkRule) -> None:
            """把网络持久允许交给当前执行策略的 Effect owner。"""
            execution_policy = self.workspace_runtime.execution_policy
            persist = getattr(execution_policy, "persist_network_rule", None)
            if not callable(persist):
                raise RuntimeError("network policy persistence is unavailable")
            persist(rule)

        workspace_runtime_factory = runtime_services.create_workspace_runtime
        if workspace_runtime_factory is None:
            raise TypeError("workspace runtime factory is required")
        self.workspace_runtime = workspace_runtime_factory(
            self.history_workspace,
            application_layout=self.application_layout,
            process_capability=runtime_services.process_capability,
            interactive_process_capability=(
                runtime_services.interactive_process_capability
            ),
            network_access=self.settings.permissions.network_access,
            network_policy=network_policy,
            network_blocked_handler_factory=network_blocked_handler_factory,
        )
        network_service_holder["service"] = NetworkApprovalService(
            self.approval_coordinator,
            network_policy,
            rule_sink=persist_network_rule,
        )
        self.network_approval_service = network_service_holder["service"]

        self.execution = ExecutionResources(
            tool_runtime_builder=runtime_services.create_tool_runtime,
            client_registry_factory=(
                lambda: runtime_services.create_client_tool_registry(
                    self.workspace_runtime.coding,
                    javascript=self.javascript_execution,
                    desktop=self.desktop_execution,
                    image_reader=self.workspace_runtime.image_reader,
                    execution_policy=self.workspace_runtime.execution_policy,
                    approval_coordinator=self.approval_coordinator,
                    features=self.features,
                )
            ),
            mcp_config=self.settings.config,
            await_cleanup=self.lifecycle.await_cleanup,
        )

        history = LocalConversationHistory(
            history_store,
            existing_transcript_path_for=transcripts.existing_path_for_session,
            transcript_entries_for=lambda path: transcripts.reader(path).read(),
        )
        deletion_store = SQLiteSessionDeletionStore(
            history=history_store,
            graphs=HistoricalAgentIndex(agent_graph_db_path()),
            runs=SQLiteRunStore(agent_runtime_db_path()),
            effects=LocalEffectJournal(
                effect_journal_db_path(),
                cid="cid_delete_00000000",
                sid="sid_delete_0_000000",
            ),
            approvals=SQLiteApprovalFactStore(approval_fact_db_path()),
            transcripts=transcripts,
        )
        root = application_layout.root if application_layout else Path(__file__).resolve().parent
        receiver = self.frontend.runtime
        self.local_sessions = NativeSessions(
            NativeRuntime.discover(
                root, state_home(), active_preferences=self.settings.preference_config,
                resolver=kernel_resolver(application_layout),
                extension_settings=self._extension_settings,
                mcp_menu=lambda: self.execution.external_mcp,
                skill_settings=lambda: self.settings.config.load().get("skills"),
                on_warning=self._kernel_warning,
                on_skills=receiver.refresh_skills if isinstance(receiver, SkillCatalogReceiver) else None,
            ),
            history, lambda: self.history_workspace,
            transcripts.writer, transcripts.path_for_session,
        )

        async def close_session(cid: str, sid: str) -> None:
            """结束内核会话时一并撤销该会话的宿主执行与联网授权。"""
            try:
                await self.local_sessions.close_session(cid, sid)
            finally:
                network_policy.clear_session(sid)
                await grants.clear(sid)

        self.conversation = RootConversationSession(
            history,
            workspace=lambda: self.history_workspace,
            permissions=lambda: self.settings.permissions,
            preference_config=self.settings.preference_config,
            fresh_preferences=(
                lambda ttl_sec: self.settings.fresh_preferences(ttl_sec=ttl_sec)
            ),
            output_record_path=str(self.report.output_record_path or ""),
            transcript_factory=transcripts.writer,
            transcript_path_for=transcripts.path_for_session,
            javascript_session_cleanup=self.javascript_lifecycle.close_session,
            desktop_session_cleanup=self.desktop_lifecycle.close_session,
            event_session_close=close_session,
            await_cleanup=self.lifecycle.await_cleanup,
            session_deletion_store=deletion_store,
            thread_deletion=self.local_sessions,
        )
        self.subagents = NativeAgents(self.local_sessions)
        self.file_search = NativeFileSearch(self.local_sessions.runtime)
        self.thread_tasks = NativeTasks(self.local_sessions)
        self.terminals = NativeTerminals(self.local_sessions, self.conversation)
        self.service_runtime = ServiceRuntimeOwner()

        self.subscription = SubscriptionRuntimeOwner(
            self,
            runtime_factory=_bind_subscription_runtime(
                runtime_services.create_subscription_runtime,
                runtime_services,
            ),
        )
        self.resources: ProcessResourcePort = ProcessResourceOwner(
            close_subscription=self.subscription.close,
            cancel_service_startup=self.service_runtime.cancel_startup,
            close_approvals=self.approval_coordinator.close,
            close_javascript=self.javascript_lifecycle.close,
            close_desktop=self.desktop_lifecycle.close,
            close_workspace=self.workspace_runtime.close,
            close_execution=self._close_execution,
            close_service=self._close_services,
            observe_failure=_observe_resource_close_failure,
        )

        observe(
            "application_host.ready",
            run_id=self.report.run_id,
            workspace=self.history_workspace,
            animate=self.activity.enabled,
            client_tools=self.execution.client_tool_count(),
        )

    async def _close_execution(self) -> None:
        """先停用内核回调，再释放宿主扩展。"""
        try:
            await self.local_sessions.close()
        finally:
            await self.execution.close()

    async def _close_services(self) -> None:
        """按组合根顺序关闭内置配置宿主和工具服务。"""
        configuration_service = self.configuration_service
        try:
            if configuration_service is not None:
                await configuration_service.stop()
        finally:
            await self.service_runtime.close()

    def configuration_service_url(self) -> str:
        """返回已启动的内置配置服务地址。"""
        configuration_service = self.configuration_service
        if configuration_service is None:
            raise RuntimeError("configuration service is not available")
        return configuration_service.address.base_url

    @property
    def animate(self) -> bool:
        """返回当前入口是否启用活动展示。"""
        return self.activity.enabled

    @property
    def workspace_root(self) -> str:
        """返回当前根轮次绑定的工作区。"""
        return self.history_workspace

    def capture_environment(
        self,
        *,
        cwd: str,
        workspace_root: str,
    ) -> dict[str, typing.Any] | None:
        """捕获当前轮次使用的客户端环境快照。"""
        return capture_turn_environment(
            self,
            cwd=Path(cwd),
            workspace_root=Path(workspace_root),
        )

    def _extension_settings(self, cwd: str) -> tuple[tuple[HookDefinitionConfig, ...], ThawedJsonValue]:
        """用同一次工作区解析冻结 Hook 信任和对应服务配置。"""
        workspace = Path(cwd).resolve()
        resolution = self.settings.config.resolve(workspace=workspace)
        return self.hooks.approved(workspace, resolution), resolution.config.get("mcp_servers")

    def set_history_workspace(self, workspace: str | Path) -> str:
        """原子替换后续 Turn 使用的工作区能力和工具注册表。"""
        normalized = normalize_workspace(workspace)
        if normalized and normalized != self.history_workspace:
            self.workspace_runtime.replace(normalized)
            self.history_workspace = normalized
            self.execution.external_mcp.reset()
            self.execution.rebuild_client_registry()
            observe("workspace.changed", workspace=self.history_workspace)
        return self.history_workspace

    def _kernel_warning(self, cwd: str, message: str) -> None:
        """在当前工作区显示内核警告，命令行输出与模型正文分离。"""
        if cwd != self.history_workspace:
            return
        warning = " ".join(redact_external_text(message).split())[:500]
        if warning:
            self.frontend.application.emit(ApplicationView(
                type="config.warning", renderable=f"Warning: {warning}",
                payload={"warnings": (warning,), "stream": "stderr"},
            ))

    async def skill_catalog(self) -> tuple[SkillSpec, ...]:
        """为当前工作区加载内核技能，目录不可用时仍允许用户进入输入界面。"""
        try:
            return await self.local_sessions.runtime.list_skills(str(self.history_workspace))
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            observe_exception("skills.discovery.failed", error, level="WARNING")
            return ()

    async def prepare_workspace(
        self, workspace: Path, resolution: ConfigResolution,
    ) -> WorkspaceChange:
        """组合目标配置及工具依赖，交由 Harness 在根会话边界提交。"""
        normalized = normalize_workspace(workspace)
        settings = self.settings.prepare_workspace(workspace, resolution)
        features = FeatureSettings.from_config(resolution.config)
        agents = AgentSettings.from_config(resolution.config)
        resources = self.workspace_runtime.prepare(
            normalized, network_access=settings.permissions.network_access,
        )
        try:
            client = self.runtime_services.create_client_tool_registry(
                resources.coding,
                javascript=self.javascript_execution,
                desktop=self.desktop_execution,
                image_reader=resources.image_reader,
                execution_policy=resources.execution_policy,
                approval_coordinator=self.approval_coordinator,
                features=features,
            )
        except BaseException:
            await self.lifecycle.await_cleanup(resources.coding.close())
            raise

        def publish() -> None:
            """同步发布组合阶段已验证的工作区绑定。"""
            settings.commit()
            self.history_workspace = normalized
            self.features = features
            self.agent_settings = agents
            self.hook_startup_warnings = resolution.hook_warnings
            self.execution.activate_client_registry(client)

        return WorkspaceChange(
            self.workspace_runtime,
            resources,
            publish=publish,
            external_mcp=self.execution.external_mcp,
        )


if __name__ == '__main__':
    pass
