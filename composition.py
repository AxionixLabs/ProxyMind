# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing
from pathlib import Path

from agent.adapters.protocol.native_agents import NativeAgents
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_file_search import NativeFileSearch
from agent.adapters.protocol.native_sessions import NativeSessions
from agent.adapters.protocol.native_tasks import NativeTasks
from agent.adapters.protocol.native_terminals import NativeTerminals
from agent.application import RuntimeServices
from agent.application.approvals.coordinator import ApprovalCoordinator
from agent.application.approvals.legacy import DomainApprovalCoordinator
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
from agent.domain.hooks import HookDefinitionConfig
from agent.protocol.json_value import ThawedJsonValue
from agent.domain.policies import PermissionSettings
from agent.harness.execution.resources import ExecutionResources
from agent.harness.process_resources import ProcessResourceOwner
from agent.harness.sessions.environment import EnvironmentSession
from agent.harness.sessions.root import RootConversationSession
from agent.harness.sessions.workspace_change import WorkspaceChange
from agent.ports import (
    AttachmentStatePort,
    FrontendActivityPort,
    FrontendPort,
    HookRegistryPort,
    ProcessLifecyclePort,
    ProcessResourcePort,
    TurnCompletionPresenterPort,
)
from agent.ports.environment import (
    EnvironmentChoice,
    EnvironmentSwitchError,
)
from agent.ports.presentation import ApplicationView
from agent.stores.agents.graph import HistoricalAgentIndex
from agent.stores.runs.store import SQLiteRunStore
from agent.stores.approvals.facts import SQLiteApprovalFactStore
from agent.stores.approvals.grants import InMemorySessionGrantStore
from agent.stores.sessions import (
    ConversationHistoryStore,
    normalize_workspace,
)
from agent.stores.sessions.deletion import SQLiteSessionDeletionStore
from infrastructure.config.execution_environment import EnvironmentSettings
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
from infrastructure.errors import AppError
from infrastructure.mcp.errors import redact_external_text
from infrastructure.mcp.settings import (
    McpSettings,
    effective_servers,
)
from infrastructure.persistence.conversation_history import LocalConversationHistory
from infrastructure.persistence.transcripts import ConversationTranscriptStore
from infrastructure.services.runtime_owner import ServiceRuntimeOwner
from infrastructure.services.configuration_host import ConfigServiceRuntime
from infrastructure.services.tool_credentials import issue_tool_token
from infrastructure.services.turn_environment import capture_turn_environment
from infrastructure.sidecars.sky import SkyRuntime
from infrastructure.update.kernel import kernel_resolver
from observability import (
    observe,
    observe_exception,
)
from observability.reporting import RunReport

__all__ = ("ApplicationHost",)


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


def _session_stores(
    directory: Path | None,
) -> tuple[LocalConversationHistory, ConversationTranscriptStore, SQLiteSessionDeletionStore]:
    """按执行端分隔会话目录和历史索引，其余账本以独立会话标识寻址。"""
    store = ConversationHistoryStore(directory / "history.db" if directory else conversation_history_db_path())
    transcripts = ConversationTranscriptStore(directory / "sessions" if directory else None)
    history = LocalConversationHistory(
        store,
        existing_transcript_path_for=transcripts.existing_path_for_session,
        transcript_entries_for=lambda path: transcripts.reader(path).read(),
    )
    deletion = SQLiteSessionDeletionStore(
        history=store,
        graphs=HistoricalAgentIndex(agent_graph_db_path()),
        runs=SQLiteRunStore(agent_runtime_db_path()),
        effects_path=effect_journal_db_path(),
        approvals=SQLiteApprovalFactStore(approval_fact_db_path()),
        transcripts=transcripts,
    )
    return history, transcripts, deletion


class ApplicationHost:
    """组合进程级协作者，并向各入口暴露职责化端口。

    本类只存在于组合边界，不拥有领域状态机。Session、工具、前端活动和资源
    关闭分别由对应 owner 持有；调用方不得通过本类添加同义生命周期 facade。
    """

    def __init__(
        self,
        *,
        workspace_root: str | Path | None,
        application_layout: ApplicationLayout | None,
        runtime_services: RuntimeServices,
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

        history, transcripts, deletion_store = _session_stores(None)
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

        self.execution = ExecutionResources(
            mcp_config=McpSettings(self.settings.config),
            issue_token=issue_tool_token,
        )

        root = application_layout.root if application_layout else Path(__file__).resolve().parent
        sky = SkyRuntime(root)
        receiver = self.frontend.runtime
        self.local_sessions = NativeSessions(
            NativeRuntime.discover(
                root, state_home(), active_preferences=self.settings.preference_config,
                resolver=kernel_resolver(application_layout),
                extension_settings=self._extension_settings,
                mcp_menu=lambda: self.execution.external_mcp,
                service_token=self._local_service_token,
                skill_settings=lambda: self.settings.config.load().get("skills"),
                service_settings=lambda: self.settings.config.load().get("services"),
                desktop_available=lambda: sky.desktop_ready and self.features.js_repl and self.features.computer,
                sky_server=lambda: sky.server(
                    enabled=self.features.js_repl, computer=self.features.computer,
                    on_warning=lambda message, cwd=self.history_workspace: self._kernel_warning(cwd, message),
                ),
                on_warning=self._kernel_warning,
                on_skills=receiver.refresh_skills if isinstance(receiver, SkillCatalogReceiver) else None,
            ),
            history, lambda: self.history_workspace,
            transcripts.writer, transcripts.path_for_session,
        )

        async def close_session(cid: str, sid: str) -> None:
            """结束内核会话时清空对应的宿主交互授权。"""
            try:
                await self.local_sessions.close_session(cid, sid)
            finally:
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
            event_session_close=close_session,
            await_cleanup=self.lifecycle.await_cleanup,
            session_deletion_store=deletion_store,
            thread_deletion=self.local_sessions,
        )
        self.subagents = NativeAgents(self.local_sessions)
        self.file_search = NativeFileSearch(self.local_sessions.runtime)
        self.thread_tasks = NativeTasks(self.local_sessions)
        self.terminals = NativeTerminals(self.local_sessions, self.conversation)
        self._local_runtime = self.local_sessions.runtime
        self._environment_settings = EnvironmentSettings(state_home())
        self.environment = EnvironmentSession(self._environment_settings, self._activate_environment)
        self.service_runtime = ServiceRuntimeOwner()

        self.resources: ProcessResourcePort = ProcessResourceOwner(
            cancel_service_startup=self.service_runtime.cancel_startup,
            close_approvals=self.approval_coordinator.close,
            close_execution=self._close_execution,
            close_service=self._close_services,
            observe_failure=_observe_resource_close_failure,
        )

        observe(
            "application_host.ready",
            run_id=self.report.run_id,
            workspace=self.history_workspace,
            animate=self.activity.enabled,
        )

    async def _local_service_token(self) -> str | None:
        """每个已链接的本地轮次先核实服务身份，失败时不向内核交付凭据。"""
        if not self.execution.is_service_linked():
            return None
        manager = self.service_runtime.manager
        try:
            if manager is None or await manager.verified_instance() is None:
                raise RuntimeError("Local tool service is unavailable. Reconnect it and try again.")
            return self.execution.service_token()
        except AppError as error:
            raise RuntimeError(str(error.message)) from None

    async def _activate_environment(self, choice: EnvironmentChoice, *, restore: bool) -> None:
        """装配独立运行目标，只有显式切换成功才写入用户选择。"""
        sessions = self.local_sessions
        if sessions.active_threads or sessions.controls:
            raise EnvironmentSwitchError("Finish the current turn before switching environments.")
        runtime = self._local_runtime
        if choice.remote:
            origin = choice.server_url
            if not origin:
                raise EnvironmentSwitchError("Enter a cloud server address.")
            runtime = runtime.cloud(origin, lambda rejected: self._environment_settings.token(origin, rejected))
            if not restore:
                try:
                    async with asyncio.timeout(15):
                        await runtime.probe()
                except EnvironmentSwitchError:
                    raise
                except (RuntimeError, OSError, ValueError):
                    raise EnvironmentSwitchError("Cannot connect to Cloud. Check the server address and try again.") from None
        if runtime.server_url == sessions.runtime.server_url:
            await sessions.close()
            return
        history, transcripts, deletion = _session_stores(runtime.home if choice.remote else None)
        search = NativeFileSearch(runtime)

        def publish() -> None:
            """在旧连接关闭后同步替换后续轮次所用的全部引用。"""
            if not restore:
                self._environment_settings.save(choice)
            sessions.rebind(runtime, history, transcripts.writer, transcripts.path_for_session)
            self.file_search = search
            self.execution.external_mcp.reset()

        await sessions.close()
        await self.conversation.switch_environment(
            history=history,
            transcript_path_for=transcripts.path_for_session,
            transcript_factory=transcripts.writer,
            deletion_store=deletion,
            publish=publish,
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
        return self.hooks.approved(workspace, resolution), effective_servers(resolution.config)

    def set_history_workspace(self, workspace: str | Path) -> str:
        """切换后续会话的工作区并清空上个目录的临时选择。"""
        normalized = normalize_workspace(workspace)
        if normalized and normalized != self.history_workspace:
            self.history_workspace = normalized
            self.execution.external_mcp.reset()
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
        if self.local_sessions.remote:
            return ()
        try:
            return await self.local_sessions.runtime.list_skills(str(self.history_workspace))
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            observe_exception("skills.discovery.failed", error, level="WARNING")
            return ()

    def prepare_workspace(
        self, workspace: Path, resolution: ConfigResolution,
    ) -> WorkspaceChange:
        """组合目标配置及工具依赖，交由 Harness 在根会话边界提交。"""
        normalized = normalize_workspace(workspace)
        settings = self.settings.prepare_workspace(workspace, resolution)
        features = FeatureSettings.from_config(resolution.config)
        agents = AgentSettings.from_config(resolution.config)

        def publish() -> None:
            """同步发布组合阶段已验证的工作区绑定。"""
            settings.commit()
            self.history_workspace = normalized
            self.features = features
            self.agent_settings = agents
            self.hook_startup_warnings = resolution.hook_warnings

        return WorkspaceChange(publish=publish, external_mcp=self.execution.external_mcp)


if __name__ == '__main__':
    pass
