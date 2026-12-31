# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import functools
import os
import typing
from pathlib import Path

from agent.adapters.protocol.native import NativeKernel
from agent.adapters.protocol.native_compaction import NativeCompaction
from agent.application import RuntimeServices
from agent.application.approvals.presenter import ApprovalPresenterPort
from agent.application.config.settings import (
    AgentSettings,
    FeatureSettings,
)
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_login import NativeMcpLogin
from agent.application.mcp.oauth import McpOAuthService
from agent.application.turns.compact_result import CompactResult
from agent.application.turns.run_result import RunResult
from agent.application.turns.observation import TurnObservationCallbacks
from agent.composition import create_runtime_services
from agent.domain.policies import PermissionSettings
from agent.harness.execution.compaction import compact_conversation
from agent.harness.execution.root_runner import run_root_turn
from agent.harness.hooks.registry import HookRegistry
from agent.harness.process_lifecycle import ProcessLifecycle
from agent.ports import (
    CompactProgress,
    FrontendPort,
    HookRegistryPort,
)
from agent.protocol import ReviewIntent
from agent.protocol.json_value import ThawedJsonValue
from composition import ApplicationHost
from frontends.cli.entry import run
from frontends.interaction.attachments import Attach
from frontends.mcp.server import run_mcp_server
from frontends.runtime import (
    FrontendActivity,
)
from frontends.terminal.worked import emit_worked_footer
from frontends.tui.features.conversation import ConversationCompactor
from infrastructure.config.paths import ApplicationLayout
from infrastructure.config.preferences import Preferences
from infrastructure.config.runtime_paths import state_home
from infrastructure.config.session import ConfigSession
from infrastructure.platform.animation import AsyncAnimManager
from infrastructure.platform.browser import open_browser_url
from infrastructure.services.turn_environment import (
    capture_active_turn_environment,
    capture_turn_environment,
)
from infrastructure.services.configuration_host import ConfigServiceRuntime
from infrastructure.update.kernel import kernel_resolver
from observability.reporting import RunReport


@typing.runtime_checkable
class _ComposedFrontend(FrontendPort, typing.Protocol):
    """描述进程组合根装配应用宿主所需的完整前端能力。"""

    @property
    def interaction(self) -> ApprovalPresenterPort:
        """返回工具审批展示端口。"""
        ...


class BoundRootTurnRunner:
    """绑定普通 Turn 与 Review Turn 共用的进程级执行能力。"""

    async def __call__(
        self,
        controller: ApplicationHost,
        pref_config: dict[str, typing.Any] | None = None,
        *,
        message: str,
        native_review: ReviewIntent | None = None,
        native_shell: bool = False,
        **kwargs: typing.Any,
    ) -> RunResult:
        """执行绑定进程级能力的根轮次。"""
        remote = controller.local_sessions.remote
        if remote:
            # 仅供宿主呈现内核的审批请求。本机的免确认选项不影响云端，也不覆盖服务端策略。
            kwargs["permissions"] = PermissionSettings("read-only", "on-request")
        return await run_root_turn(
            controller.conversation,
            {} if remote else pref_config,
            message=message,
            kernel=NativeKernel(
                controller.local_sessions.runtime, controller.conversation.history, controller.elicitation,
                review_request=native_review,
                user_shell=native_shell,
                features=controller.features,
                agents=controller.agent_settings,
                sessions=controller.local_sessions,
                terminals=controller.terminals,
            ),
            approval_coordinator=controller.approval_coordinator,
            lifecycle=controller.turn_foreground_lifecycle,
            session_factory=controller.frontend.session_factory,
            transcript_factory=controller.conversation.transcript_factory,
            cleanup=controller.conversation,
            session_context=controller,
            session_state=controller.conversation,
            **kwargs,
        )

    async def review(
        self,
        controller: ApplicationHost,
        pref_config: dict[str, typing.Any],
        *,
        request: ReviewIntent,
        environment_snapshot: typing.Mapping[str, ThawedJsonValue] | None,
        hint: str,
        callbacks: TurnObservationCallbacks | None = None,
    ) -> RunResult:
        """执行绑定进程级能力的只读 Review Turn。"""
        return await self(
            controller, pref_config,
            message=hint,
            native_review=request, permissions=PermissionSettings("read-only", "never"),
            source="review", metadata={"cid": request.cid, "sid": request.sid},
            turn_id=request.turn_id, session_mode=request.session_mode,
            on_turn_input_context=callbacks.input_context if callbacks else None,
            on_turn_input_event=callbacks.input_event if callbacks else None,
            on_turn_stream_end=callbacks.stream_end if callbacks else None,
            on_turn_interrupted=callbacks.interrupted if callbacks else None,
        )


def bind_conversation_compactor(host: object) -> ConversationCompactor:
    """在进程组合根绑定当前应用宿主的会话压缩用例。"""
    if not isinstance(host, ApplicationHost):
        raise TypeError("conversation compactor host must be ApplicationHost")

    async def compact(
        *, pref_config: dict[str, typing.Any], source: str, on_progress: CompactProgress | None = None,
    ) -> CompactResult:
        """每次压缩使用当前环境的连接与工作区。"""
        sessions = host.local_sessions
        return await compact_conversation(
            host.conversation,
            NativeCompaction(sessions.runtime, host.conversation.workspace_root, sessions),
            pref_config={} if sessions.remote else pref_config,
            source=source,
            on_progress=on_progress,
        )

    return compact


def create_application_host(
    *,
    config_session: ConfigSession,
    preferences: Preferences,
    permissions: PermissionSettings,
    frontend: _ComposedFrontend,
    report: RunReport,
    hook_registry: HookRegistryPort,
    runtime_services: RuntimeServices,
    application_layout: ApplicationLayout | None,
    configuration_service: ConfigServiceRuntime | None = None,
    workspace_root: str | os.PathLike[str] | None = None,
    animation: AsyncAnimManager | None = None,
    animation_enabled: bool = True,
    hook_startup_warnings: tuple[str, ...] = (),
    agent_settings: AgentSettings | None = None,
    feature_settings: FeatureSettings | None = None,
) -> ApplicationHost:
    """在唯一进程组合根装配应用宿主的前端侧依赖。"""
    if not isinstance(frontend, _ComposedFrontend):
        raise TypeError("application frontend is incomplete")
    fallback_animation = animation or AsyncAnimManager()
    activity = FrontendActivity(
        frontend.runtime,
        fallback_animation,
        enabled=animation_enabled,
    )
    return ApplicationHost(
        workspace_root=(
            os.fspath(workspace_root)
            if workspace_root is not None
            else None
        ),
        application_layout=application_layout,
        runtime_services=runtime_services,
        config_session=config_session,
        configuration_service=configuration_service,
        preferences=preferences,
        permissions=permissions,
        frontend=frontend,
        lifecycle=ProcessLifecycle(),
        activity=activity,
        hook_registry=hook_registry,
        report=report,
        approval_presenter=frontend.interaction,
        attachment_state=Attach(),
        turn_completion_presenter=emit_worked_footer,
        hook_startup_warnings=hook_startup_warnings,
        agent_settings=agent_settings,
        feature_settings=feature_settings,
    )


def create_hook_registry(*, bypass_hook_trust: bool = False) -> HookRegistry:
    """在进程组合根创建绑定本机资源的 Hook registry。"""
    return HookRegistry(bypass_hook_trust=bypass_hook_trust)


def create_mcp_oauth_service(config_root: Path) -> McpOAuthService:
    """将登录请求交给与执行阶段共用状态目录的内核。"""
    return NativeMcpLogin(
        NativeRuntime.discover(Path(__file__).resolve().parent, state_home(), resolver=kernel_resolver(None)),
        config_root, open_browser_url,
    )


if __name__ == "__main__":
    process_runtime_services = create_runtime_services(
        create_hook_registry=create_hook_registry,
    )
    root_turn_runner = BoundRootTurnRunner()
    raise SystemExit(run(
        entry_file=__file__,
        runtime_services=process_runtime_services,
        mcp_server_runner=functools.partial(
            run_mcp_server,
            application_host_factory=create_application_host,
            turn_runner=root_turn_runner,
            environment_snapshot_provider=capture_turn_environment,
        ),
        application_host_factory=create_application_host,
        turn_runner=root_turn_runner,
        mcp_oauth_factory=create_mcp_oauth_service,
        environment_snapshot_provider=capture_active_turn_environment,
        conversation_compactor_factory=bind_conversation_compactor,
    ))
