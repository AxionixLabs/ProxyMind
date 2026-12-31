# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import enum
import re
import typing
from dataclasses import (
    dataclass,
    replace
)
from pathlib import Path
from urllib.parse import urlsplit

from agent.ports.conversation import LocalSessionsPort
from agent.ports.session_deletion import SessionDeletionResult
from agent.ports.presentation import (
    ApplicationView,
    StyledBlock,
    TextSpan,
)
from agent.protocol.commands import GoalRun
from agent.stores.sessions import INTERACTIVE_HISTORY_SOURCES
from frontends.terminal.text import sanitize_terminal_line
from frontends.tui.contracts.resume import (
    ResumeRow,
    ResumeSessionStatus
)
from infrastructure.config.store import ConfigStoreError
from infrastructure.platform.file_assist import FileAssist
from infrastructure.platform.git_review import WorkspaceReviewGitService
from protocol.schema.review import ReviewTarget
from infrastructure.services.runtime_setup import service_runtime_asset_missing
from metadata import const
from protocol.schema.identifiers import (
    new_request_id,
    normalize_request_id,
)
from .barriers import TuiForegroundTasks
from .state import TuiSessionState
from frontends.tui.features.resume import resume_history_session
from ..core.interrupt import InterruptDisposition
from ..core.models import FragmentBlock
from ..core.runtime import TuiRuntime
from ..core.styles import (
    BODY_STYLE,
    BRIGHT_STYLE,
    FAILURE_STYLE,
    command_result_block,
    failure_text_block,
    fragment_block,
    info_text_block,
    text_block
)
from ..features.agents import manage_agents
from ..features.context import ignored_tui_input
from ..features.conversation import (
    ConversationCompactor,
    ForkLiveStatus,
    compact_current_conversation,
    confirm_archive_session,
    confirm_delete_session,
    copy_last_assistant_reply,
    copy_whole_assistant_reply,
    fork_current_conversation,
    render_compact_failure,
    render_compact_result,
    render_fork_failure,
    render_fork_interrupted,
    render_fork_result
)
from ..features.diff import show_workspace_diff
from ..features.tool_service import (
    choose_tool_service_profile,
    confirm_runtime_download,
    download_service_runtime,
    open_tool_service_home,
    render_tool_service_command_failure,
    render_tool_service_download_result,
    render_tool_service_home_failure,
    render_tool_service_home_result,
    render_tool_service_interrupted,
    render_tool_service_mode_result,
    render_tool_service_notice,
    render_tool_service_stop_failure,
    render_tool_service_stop_result,
    stop_tool_service_runtime,
    unlink_tool_service_runtime
)
from ..features.history import (
    HistoryResumePreviewLoader,
    HistoryResumeTranscriptLoader,
    choose_history_session,
)
from ..features.hooks import manage_hooks
from ..features.listener import (
    choose_listener_action,
    parse_listener_command,
    render_listener_status
)
from ..features.mailbox import TuiMailboxFeature
from ..features.mcp import (
    McpAction,
    all_mcp_request,
    choose_mcp_action,
    parse_mcp_command,
    inspect_mcp_status,
    render_mcp_unavailable,
)
from ..features.model import (
    ReasoningEffortDirection,
    choose_model_effort,
    choose_provider,
    exchange_pref_value,
    model_changed_status_block,
    next_model_reasoning_effort,
    persist_primary_pref,
    provider_changed_status_block,
    reasoning_effort_boundary_status_block,
    render_model_effort_status,
    save_active_provider
)
from ..features.permissions import (
    choose_permissions_mode,
    render_permissions_status
)
from ..features.processes import (
    append_exec_stream_snapshot,
    manage_exec_sessions,
    stop_all_exec_sessions
)
from ..features.review import (
    ReviewMenuController,
    WorkspaceReviewCatalogPort,
    WorkspaceReviewPreparationPort,
)
from ..features.shell import parse_shell_escape
from ..features.skills import choose_skill
from ..features.tools import print_available_tools
from ..features.transcript_export import export_conversation
from ..prompting.commands import (
    StreamCommandPolicy,
    TUI_COMMANDS,
    TuiCommandSpec,
    command_spec,
    matches_command,
    resolve_tui_command,
    slash_command_notice_message,
    stream_command_policy
)

if typing.TYPE_CHECKING:
    from ..application import TuiApplicationHost

MODEL_COMMAND_PATTERN = re.compile(
    rf"^\s*{re.escape(command_spec('model').command)}(?:\s+(.+))?\s*$",
    re.IGNORECASE
)

_BARRIER_STREAM_POLICIES: typing.Final[frozenset[StreamCommandPolicy]] = (
    frozenset[StreamCommandPolicy]({
        "background_barrier",
        "interactive_panel",
        "settings_settlement",
    })
)


@dataclass(frozen=True, slots=True)
class StreamLocalAction(object):
    """描述不阻塞当前轮次或下一轮输入的本地异步动作。"""
    key: str
    name: str
    factory: typing.Callable[
        [],
        typing.Coroutine[typing.Any, typing.Any, None],
    ]


@dataclass(frozen=True, slots=True)
class StreamBarrierAction(object):
    """描述不阻塞当前轮次但必须先于下一轮完成的动作。"""
    start: typing.Callable[[], bool]


StreamResolvedAction = StreamLocalAction | StreamBarrierAction


@dataclass(frozen=True, slots=True)
class StreamCommandRequest(object):
    """保存一次已授权流式命令的规范输入。"""
    value: str
    normalized: str
    cancel_turn: typing.Callable[[], InterruptDisposition]


StreamActionResolver = typing.Callable[
    [StreamCommandRequest],
    StreamResolvedAction,
]


class DispatchAction(enum.Enum):
    """描述一项输入完成命令分派后的下一步。"""
    HANDLED = "handled"
    MODEL_TURN = "model_turn"
    USER_SHELL = "user_shell"
    REVIEW_TURN = "review_turn"
    GOAL_TURN = "goal_turn"
    EXIT = "exit"


class TuiCommandDispatcher(object):
    """分派 TUI shell、斜杠命令和普通模型输入。"""

    def __init__(
        self,
        host: "TuiApplicationHost",
        runtime: TuiRuntime,
        state: TuiSessionState,
        foreground_tasks: TuiForegroundTasks,
        *,
        protocol_client: LocalSessionsPort,
        conversation_compactor: ConversationCompactor | None = None,
        configuration_service_url: typing.Callable[[], str] | None = None,
        review_catalog: WorkspaceReviewCatalogPort | None = None,
        review_preparation: WorkspaceReviewPreparationPort | None = None,
    ) -> None:
        """初始化当前组件的依赖和运行状态。"""
        self.host = host
        self.runtime = runtime
        self.state = state
        self.foreground_tasks = foreground_tasks
        self.protocol_client = protocol_client
        self.conversation_compactor = conversation_compactor
        self.configuration_service_url = configuration_service_url
        review_git = WorkspaceReviewGitService()
        self.review_catalog = review_catalog or review_git
        self.review_preparation = review_preparation or review_git
        self.application = host.frontend.application
        self.mailbox = TuiMailboxFeature(runtime, host)
        self._goal: GoalRun | None = None
        self._prepared_review: ReviewTarget | None = None
        self._local_tasks: dict[str, asyncio.Task[None]] = {}
        self._stream_action_resolvers = self._build_stream_action_resolvers()
        self._validate_stream_action_resolvers()

    def take_goal(self) -> GoalRun:
        """仅将本次用户明确指定的目标移交给前台根轮次。"""
        goal, self._goal = self._goal, None
        if goal is None:
            raise RuntimeError("没有待启动的目标")
        return goal

    def take_prepared_review(self) -> ReviewTarget:
        """取出一次命令分派已冻结且尚未执行的 Review。"""
        prepared = self._prepared_review
        if prepared is None:
            raise RuntimeError("a prepared Review is not available")
        self._prepared_review = None
        return prepared

    def _build_stream_action_resolvers(
        self,
    ) -> dict[str, StreamActionResolver]:
        """构建由命令目录键驱动的流式动作注册表。"""
        return {
            "permissions": lambda _request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Model permissions",
                    lambda: self._update_permissions(present_on_cancel=False),
                )
            ),
            "model": self._resolve_stream_model_action,
            "provider": lambda _request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Model provider",
                    lambda: self._switch_provider(present_on_cancel=False),
                )
            ),
            "effort": lambda _request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Reasoning effort",
                    lambda: self._choose_effort(present_on_cancel=False),
                )
            ),
            "tool_service_mode": lambda _request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Local tool mode",
                    lambda: self._choose_tool_service_mode(
                        present_on_cancel=False,
                        wait_for_download=False,
                    ),
                )
            ),
            "preferences": lambda _request: StreamLocalAction(
                key="preferences",
                name="tui preferences browser",
                factory=self._open_preferences,
            ),
            "web": lambda request: StreamLocalAction(
                key="web",
                name="tui web browser",
                factory=lambda: self._open_web(connect=request.normalized == "/web connect"),
            ),
            "tools": lambda _request: StreamLocalAction(
                key="tools",
                name="tui tools snapshot",
                factory=self._show_tools,
            ),
            "hooks": lambda _request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Hooks menu",
                    lambda: manage_hooks(self.runtime, self.host),
                )
            ),
            "agent": lambda _request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Agents menu",
                    lambda: manage_agents(self.runtime, self.host),
                )
            ),
            "listen": lambda request: self._resolve_stream_listener_action(
                request.normalized
            ),
            "mailbox": lambda _request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Mailbox menu",
                    self.mailbox.open,
                )
            ),
            "diff": lambda _request: self._diff_local_action(),
            "export": lambda request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Export conversation",
                    lambda: export_conversation(
                        self.runtime,
                        self.host,
                        requested_path=self._command_argument(request.value),
                    ),
                )
            ),
            "raw": lambda request: StreamLocalAction(
                key="raw-output-mode",
                name="tui raw output mode",
                factory=lambda: _run_immediate_stream_action(
                    lambda: self._apply_raw_command(request.value)
                ),
            ),
            "copy": lambda _request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Copy from response",
                    lambda: copy_last_assistant_reply(
                        self.runtime,
                        self.host,
                    ),
                )
            ),
            "goal": self._task_snapshot_action,
            "queue": self._task_snapshot_action,
            "timeline": self._task_snapshot_action,
            "ps": lambda _request: StreamLocalAction(
                key="ps",
                name="tui background terminals snapshot",
                factory=lambda: self._show_exec_snapshot(streaming=True),
            ),
            "stop": lambda _request: StreamLocalAction(
                key="stop",
                name="tui stop background terminals",
                factory=lambda: stop_all_exec_sessions(
                    self.runtime,
                    self.host,
                ),
            ),
            "mcp": lambda request: self._resolve_stream_mcp_action(
                request.normalized
            ),
            "tool_service_link": lambda request: StreamBarrierAction(
                lambda: self.foreground_tasks.handle_stream_command(
                    request.value,
                    request.cancel_turn,
                )
            ),
            "tool_service_home": lambda _request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Tool Service Home preparation",
                    lambda: self._open_tool_service_home(wait_for_completion=False),
                )
            ),
            "skills": lambda _request: StreamBarrierAction(
                lambda: self.foreground_tasks.start(
                    "Skills menu",
                    self._choose_skill,
                )
            ),
        }

    def _validate_stream_action_resolvers(self) -> None:
        """校验命令目录与会话层流式动作注册表完全一致。"""
        declared = {
            command.key
            for command in TUI_COMMANDS
            if command.requires_stream_action
        }
        registered = set(self._stream_action_resolvers)
        if declared == registered:
            self._validate_stream_action_policies()
            return None

        missing = ", ".join(sorted(declared - registered)) or "none"
        unexpected = ", ".join(sorted(registered - declared)) or "none"
        raise RuntimeError(
            "Invalid stream action registry: "
            f"missing={missing}; unexpected={unexpected}"
        )

    def _validate_stream_action_policies(self) -> None:
        """校验一级命令和子命令解析动作与声明策略一致。"""
        for command in TUI_COMMANDS:
            cases = (
                (command.command, command.stream_policy),
                *(
                    (
                        f"{command.command} {subcommand}",
                        command.policy_during_task(subcommand),
                    )
                    for subcommand in command.subcommands
                ),
            )
            resolver = self._stream_action_resolvers.get(command.key)

            for value, policy in cases:
                if policy in {"reject", "interrupt"}:
                    continue
                if resolver is None:
                    raise RuntimeError(
                        f"No stream action registered for {value}"
                    )

                action = resolver(StreamCommandRequest(
                    value=value,
                    normalized=value.casefold(),
                    cancel_turn=lambda: InterruptDisposition.IGNORED,
                ))
                if policy in {"local_snapshot", "background_action"}:
                    valid = isinstance(action, StreamLocalAction)
                else:
                    valid = isinstance(action, StreamBarrierAction)
                if not valid:
                    raise RuntimeError(
                        f"Stream action policy mismatch for {value}: {policy}"
                    )

    def _resolve_stream_model_action(
        self,
        request: StreamCommandRequest,
    ) -> StreamResolvedAction:
        """解析模型查询或更新动作。"""
        matcher = MODEL_COMMAND_PATTERN.match(request.value)
        if matcher is None:
            raise RuntimeError("Registered model stream action received invalid input")
        return StreamBarrierAction(lambda: self.foreground_tasks.start(
            "Model selection",
            lambda: self._save_model(matcher),
        ))

    def _present(
        self,
        renderable: FragmentBlock | StyledBlock | None = None,
        *,
        view_type: str = "tui.output"
    ) -> None:
        """发送命令分派产生的正文展示。"""
        resolved_type = view_type

        if renderable is None and view_type == "tui.output":
            resolved_type = "tui.gap"
        self.application.emit(ApplicationView(
            type=resolved_type,
            renderable=renderable,
        ))

    @staticmethod
    def _command_argument(value: str) -> str:
        """返回命令名之后保留大小写的完整参数。"""
        parts = str(value or "").strip().split(maxsplit=1)
        return parts[1].strip() if len(parts) == 2 else ""

    async def _prepare_review(self, value: str) -> bool:
        """选择 Review 目标并在登记审查请求前冻结工作区。"""
        controller = ReviewMenuController(
            self.runtime,
            self.review_catalog,
            workspace=self.host.history_workspace,
        )
        target = await controller.choose(
            instructions=self._command_argument(value),
        )
        if target is None:
            return False
        try:
            resolved = await self.review_preparation.freeze(
                self.host.history_workspace,
                target,
            )
        except Exception as error:
            message = str(error).strip() or type(error).__name__
            self._present(failure_text_block(
                f"Unable to prepare review: {message}",
            ))
            self._present()
            return False
        if self._prepared_review is not None:
            raise RuntimeError("a prepared Review is already pending")
        self._prepared_review = resolved
        return True

    def _apply_raw_command(self, value: str) -> None:
        """执行 `/raw [on|off]` 并展示 Codex 同构反馈。"""
        argument = self._command_argument(value).casefold()
        if not argument:
            enabled = not self.runtime.document.raw_output_mode
        elif argument == "on":
            enabled = True
        elif argument == "off":
            enabled = False
        else:
            self._present(failure_text_block("Usage: /raw [on|off]"))
            return None

        self.runtime.set_raw_output_mode(enabled)
        notice = (
            "Raw output mode on: transcript text is shown for clean terminal "
            "selection."
            if enabled
            else "Raw output mode off: rich transcript rendering restored."
        )
        self._present(fragment_block(
            TextSpan("• ", BODY_STYLE),
            TextSpan(notice, BRIGHT_STYLE),
        ))

    def _finish_conversation_fork(self, status: ForkLiveStatus) -> None:
        """在普通会话分支成功后清理旧草稿并展示结果。"""
        if status.succeeded:
            self._clear_prompt_draft()
        render_fork_result(self.host, status)

    def _clear_prompt_draft(self) -> None:
        """清除当前会话尚未提交的结构化草稿。"""
        self.state.clear_pending_prompt_extras()
        self.host.attach.clear_pending_attachments()

    def _start_local_action(
        self,
        action: StreamLocalAction,
    ) -> bool:
        """启动不参与下一轮屏障的去重本地动作。"""
        previous = self._local_tasks.get(action.key)
        if previous is not None and not previous.done():
            return True

        task = self.runtime.start_background_task(
            action.factory(),
            name=action.name,
        )
        self._local_tasks[action.key] = task
        task.add_done_callback(
            lambda completed: self._forget_local_action(
                action.key,
                completed,
            )
        )
        return True

    async def _show_exec_snapshot(self, *, streaming: bool) -> None:
        """等待已发起的停止操作收尾，再读取后台终端，取消查询不影响停止操作。"""
        stopping = self._local_tasks.get("stop")
        if stopping is not None and not stopping.done():
            await asyncio.shield(stopping)
        if streaming:
            await append_exec_stream_snapshot(self.runtime, self.host)
        elif await manage_exec_sessions(self.runtime, self.host):
            self._present()

    def _diff_local_action(self) -> StreamLocalAction:
        """返回普通状态和流式状态共用的差异查询动作。"""
        return StreamLocalAction(
            key="diff",
            name="tui git diff",
            factory=self._workspace_diff_coroutine,
        )

    def _step_reasoning_effort(
        self,
        direction: ReasoningEffortDirection,
    ) -> None:
        """应用一次不持久化的推理强度快捷调整。"""
        primary = self.state.pref_config.get("primary")
        current = primary if isinstance(primary, dict) else {}
        current_effort = str(current.get("reasoning_effort") or "")
        next_effort = next_model_reasoning_effort(
            current_effort,
            direction,
        )
        if next_effort is None:
            self._present(
                reasoning_effort_boundary_status_block(
                    current_effort,
                    direction,
                ),
                view_type="tui.model_effort",
            )
            self._present()
            return None

        self.state.override_reasoning_effort(next_effort)
        self.state.apply_prompt_context(self.runtime)

    def _workspace_diff_coroutine(
        self,
    ) -> typing.Coroutine[typing.Any, typing.Any, None]:
        """在创建后台任务前固定工作目录并返回差异查询协程。"""
        cwd = Path(self.host.history_workspace).resolve()
        return show_workspace_diff(
            self.runtime,
            self.host,
            cwd=cwd,
        )

    def _forget_local_action(
        self,
        key: str,
        task: asyncio.Task[None],
    ) -> None:
        """回收已经完成的运行中本地动作。"""
        if self._local_tasks.get(key) is task:
            self._local_tasks.pop(key, None)

    def _resolve_stream_action(
        self,
        command: TuiCommandSpec,
        request: StreamCommandRequest,
    ) -> StreamResolvedAction:
        """把已授权命令解析为与声明策略匹配的运行期动作。"""
        resolver = self._stream_action_resolvers.get(command.key)
        if resolver is None:
            raise RuntimeError(
                f"No stream action registered for {command.command}"
            )
        return resolver(request)

    def _resolve_stream_listener_action(
        self,
        command: str,
    ) -> StreamResolvedAction:
        """解析活动轮次中的监听器查询、菜单或状态切换。"""
        is_listener, action = parse_listener_command(command)
        if not is_listener:
            raise RuntimeError(
                "Registered listener stream action received invalid input"
            )
        if action is None:
            return StreamBarrierAction(lambda: self.foreground_tasks.start(
                "Listener menu",
                self._choose_stream_listener_action,
            ))
        if action == "status":
            return StreamLocalAction(
                key="listen",
                name="tui listener status",
                factory=lambda: _run_immediate_stream_action(
                    lambda: render_listener_status(self.host)
                ),
            )
        return StreamBarrierAction(
            lambda: self.foreground_tasks.start_listener(
                action,
                on_succeeded=self.mailbox.bind_listener,
            )
        )

    def _resolve_stream_mcp_action(
        self,
        command: str,
    ) -> StreamResolvedAction:
        """解析活动轮次中不会破坏当前工具会话的 MCP 操作。"""
        is_mcp, action = parse_mcp_command(command)
        if not is_mcp or action is None:
            raise RuntimeError("Registered MCP stream action received invalid input")
        if action == "status":
            return StreamLocalAction(
                key="mcp",
                name="tui external mcp status",
                factory=lambda: inspect_mcp_status(self.host),
            )
        return StreamBarrierAction(
            lambda: self.foreground_tasks.handle_stream_command(
                command,
                lambda: False,
            )
        )

    def _finish_tool_service_home(self, home_url: str) -> None:
        """展示工具服务首页打开结果并刷新工作区关联状态。"""
        render_tool_service_home_result(self.host, home_url)
        self.state.invalidate_workspace()

    def copy_last_response(self) -> None:
        """按 Ctrl+O 语义异步复制调用时冻结的完整回复。"""
        snapshot = self.host.conversation.assistant_reply_snapshot()
        source = snapshot.source if snapshot is not None else ""
        self._start_local_action(StreamLocalAction(
            key="copy",
            name="tui copy whole assistant response",
            factory=lambda: copy_whole_assistant_reply(
                self.host,
                source=source,
            ),
        ))

    def decrease_reasoning_effort(self) -> None:
        """降低当前会话后续轮次使用的推理强度。"""
        self._step_reasoning_effort("lower")

    def increase_reasoning_effort(self) -> None:
        """提高当前会话后续轮次使用的推理强度。"""
        self._step_reasoning_effort("raise")

    def handle_stream_command(
        self,
        value: str,
        cancel_turn: typing.Callable[[], InterruptDisposition]
    ) -> bool:
        """分派模型流式期间可执行的本地命令。"""
        normalized = str(value or "").strip().casefold()
        policy = stream_command_policy(normalized)
        command = resolve_tui_command(normalized)

        if policy in {None, "reject"} or command is None:
            return False

        if policy == "interrupt":
            return self.foreground_tasks.handle_stream_command(
                value,
                cancel_turn,
            )

        action = self._resolve_stream_action(
            command,
            StreamCommandRequest(
                value=value,
                normalized=normalized,
                cancel_turn=cancel_turn,
            ),
        )

        if policy in {"local_snapshot", "background_action"}:
            if not isinstance(action, StreamLocalAction):
                raise RuntimeError(
                    f"Stream command {command.command} requires a local action"
                )
            return self._start_local_action(action)

        if policy in _BARRIER_STREAM_POLICIES:
            if not isinstance(action, StreamBarrierAction):
                raise RuntimeError(
                    f"Stream command {command.command} requires a barrier action"
                )
            return action.start()

        raise RuntimeError(
            f"Unsupported stream command policy for {command.command}: {policy}"
        )

    async def _choose_effort(self, *, present_on_cancel: bool = True) -> None:
        """选择并持久化模型推理强度。"""
        await self.state.refresh_preferences(self.host, ttl_sec=0.0)
        primary = self.state.pref_config.get("primary")
        current = primary if isinstance(primary, dict) else {}

        selected = await choose_model_effort(
            self.runtime,
            str(current.get("reasoning_effort") or ""),
        )

        if selected is None:
            if present_on_cancel:
                self._present()
            return None

        saved = await persist_primary_pref(
            self.host,
            command_name="model-effort",
            field_name="reasoning_effort",
            field_value=selected,
        )
        if saved is None:
            return None

        effort = saved.get("reasoning_effort") or selected

        self.state.merge_primary(saved, overrides={"reasoning_effort": effort})
        self.state.apply_prompt_context(self.runtime)
        render_model_effort_status(self.application, effort)

    async def _save_model(self, matcher: re.Match[str]) -> None:
        """解析并持久化模型命令。"""
        if not matcher.group(1):
            await self.state.refresh_preferences(self.host, ttl_sec=0.0)
            primary = self.state.pref_config.get("primary")
            current = primary if isinstance(primary, dict) else {}
            self._present(command_result_block(
                "/model",
                TextSpan(str(current.get("model") or "(not configured)"), BRIGHT_STYLE),
            ))
            self._present()
            return None

        model_value = await exchange_pref_value(
            self.application,
            matcher,
            pref_command="model",
        )
        if model_value is None:
            return None

        saved = await persist_primary_pref(
            self.host,
            command_name="model",
            field_name="model",
            field_value=model_value,
        )
        if saved is None:
            return None

        model = str(saved.get("model") or model_value)

        self.state.merge_primary(saved, overrides={"model": model})
        self.state.apply_prompt_context(self.runtime)
        self._present(model_changed_status_block(
            model,
            saved.get("reasoning_effort"),
        ))
        self._present()

    async def _switch_provider(self, *, present_on_cancel: bool = True) -> None:
        """选择并持久化当前 Provider Profile。"""
        try:
            selected = await choose_provider(
                self.runtime,
                self.host.settings.config,
            )
            if selected is None:
                if present_on_cancel:
                    self._present()
                return None
            saved = await save_active_provider(
                self.host.settings.config,
                selected,
            )
            await self.host.settings.refresh_preferences_if_stale(
                ttl_sec=0.0,
            )
        except (OSError, TypeError, ValueError) as error:
            self._present(command_result_block(
                "/provider",
                TextSpan(f"Failed: {error}", FAILURE_STYLE),
            ))
            self._present()
            return None

        primary = saved.get("primary") if isinstance(saved, dict) else {}
        current = primary if isinstance(primary, dict) else {}

        self.state.merge_primary(current)
        self.state.apply_prompt_context(self.runtime)

        self._present(provider_changed_status_block(
            current.get("name") or selected,
            current.get("kind"),
            current.get("model"),
        ))
        self._present()

    async def _update_permissions(
        self,
        *,
        present_on_cancel: bool = True,
    ) -> None:
        """选择、持久化并同步当前会话权限。"""
        selected = await choose_permissions_mode(
            self.runtime,
            self.state.permissions,
        )
        if selected is None:
            if present_on_cancel:
                self._present()
            return None

        try:
            effective = self.host.settings.apply_permissions(selected)
        except (ConfigStoreError, TypeError, ValueError) as failure:
            self._present(failure_text_block(
                f"Failed to update permissions: {failure}",
            ))
            self._present()
            return None

        self.state.permissions = effective
        self.state.apply_prompt_context(self.runtime)
        render_permissions_status(self.application, effective)

    async def _show_tools(self) -> None:
        """刷新偏好快照并展示当前可用工具。"""
        await self.state.refresh_preferences(self.host, ttl_sec=0.0)
        await print_available_tools(
            self.host,
            pref_config=self.state.pref_config,
        )

    async def _open_preferences(self) -> None:
        """在系统浏览器中打开偏好配置页面。"""
        try:
            provider = self.configuration_service_url
            if provider is None:
                raise RuntimeError("configuration service is unavailable")
            preferences_url = f"{provider()}/pref"
            await FileAssist.open_url(preferences_url)
        except Exception as failure:
            self._present(failure_text_block(
                f"Failed to open browser for {preferences_url}: {failure}",
            ))
        else:
            self._present(info_text_block(
                f"Opened {preferences_url} in your browser.",
            ))
        self._present()

    async def _open_web(self, *, connect: bool = False) -> None:
        """打开订阅提供的对话页，或本机连接资料页。"""
        try:
            if connect:
                provider = self.configuration_service_url
                if provider is None:
                    raise RuntimeError("configuration service is unavailable")
                url = f"{provider()}/agent"
            else:
                listener = self.host.subscription.current
                url = listener.web_url if listener is not None else None
                if not url:
                    self._present(text_block("• Start /listen start first, then use /web. Use /web connect to copy your API Key."))
                    self._present()
                    return
            parsed = urlsplit(url)
            if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("invalid web address")
            await FileAssist.open_url(url)
        except Exception as failure:
            self._present(failure_text_block(f"Failed to open {const.APP_DESC} Web: {failure}"))
        else:
            self._present(info_text_block(
                f"Opened {url} in your browser.",
            ))
        self._present()

    def _task_snapshot_action(self, request: StreamCommandRequest) -> StreamLocalAction:
        """活动任务内只允许查询、暂停或清除已有目标。"""
        return StreamLocalAction(
            key=request.normalized.split()[0], name="tui thread tasks",
            factory=lambda: self._show_thread_task(request.normalized),
        )

    async def _show_thread_task(self, command: str) -> None:
        """展示当前线程的任务摘要，内核事件和队列内容不进入新一轮输入。"""
        tasks = self.host.thread_tasks
        cid, sid = self.host.conversation.cid, self.host.conversation.sid
        try:
            if command == "/queue":
                messages = await tasks.queued(cid, sid)
                detail = "\n".join(f"{pos}. {sanitize_terminal_line(text)}" for pos, text in enumerate(messages, 1))
                text = detail or "No inputs queued in the kernel."
            elif command == "/timeline":
                records = await tasks.timeline(cid, sid, 25)
                text = "\n".join(
                    sanitize_terminal_line(f"{row.position}  {row.turn_id[:8]}  {row.kind}  {row.status}")
                    for row in records
                ) or "No events in this thread."
            elif command in ("/goal", "/goal pause", "/goal clear"):
                action: typing.Literal["get", "pause", "clear"] = (
                    "pause" if command == "/goal pause" else "clear" if command == "/goal clear" else "get"
                )
                goal = await tasks.goal(cid, sid, action)
                text = "No goal set."
                if goal is not None:
                    budget = f"/{goal.budget}" if goal.budget is not None else ""
                    text = f"{goal.status}  ·  {goal.tokens}{budget} tokens\n{sanitize_terminal_line(goal.objective)}"
            else:
                text = "Use /goal run <tokens> <objective> while idle, /goal pause or /goal clear."
        except (OSError, RuntimeError, ValueError) as error:
            self._present(text_block(sanitize_terminal_line(str(error)), FAILURE_STYLE))
            return
        self._present(text_block(text, BODY_STYLE))

    async def _choose_skill(self) -> None:
        """打开当前运行时可用的 skill 选择面板。"""
        await choose_skill(self.runtime, self.host.settings.config, await self.host.skill_catalog())

    async def _choose_stream_listener_action(self) -> None:
        """选择并启动不会中断当前模型轮次的监听器操作。"""
        action = await choose_listener_action(self.runtime, self.host)
        if action is None:
            return None
        self.foreground_tasks.start_listener(
            action,
            on_succeeded=self.mailbox.bind_listener,
        )

    async def _dispatch_mcp(self, mcp_action: McpAction | None) -> None:
        """执行即时 MCP 操作或建立可取消前台任务。"""
        try:
            request = (
                await choose_mcp_action(self.runtime, self.host)
                if mcp_action is None
                else all_mcp_request(self.host, mcp_action)
            )
        except RuntimeError as error:
            render_mcp_unavailable(self.host, error)
            return
        if request is None:
            self._present()
            return None

        if request.action == "status":
            await inspect_mcp_status(self.host, request)
            return None

        self.foreground_tasks.start_external_mcp(request)
        await self.foreground_tasks.wait()

    async def _resume_conversation(self) -> None:
        """选择并恢复最近的会话。"""
        records = self.host.conversation.history.recent(
            workspace=None,
            sources=INTERACTIVE_HISTORY_SOURCES,
        )
        selected = await choose_history_session(
            self.runtime,
            records,
            filter_workspace=self.host.history_workspace,
            preview_loader=HistoryResumePreviewLoader(
                self.host,
                terminal_capabilities=self.runtime.terminal_capabilities,
            ),
            transcript_loader=HistoryResumeTranscriptLoader(
                self.host,
                terminal_capabilities=self.runtime.terminal_capabilities,
            ),
            archive_session=self._archive_resume_row,
            unarchive_session=self._unarchive_resume_row,
        )
        if selected is None:
            self._present()
            return None

        session_id = str(selected.get("sid") or "").strip()

        resume_error: str | None = None
        try:
            resumed = await resume_history_session(self.host, selected)
        except Exception as error:
            resumed = None
            resume_error = str(error).strip() or type(error).__name__

        if resumed is False:
            return None
        if resumed is None:
            target_label = str(selected.get("title") or session_id).strip()
            detail = resume_error or "invalid session cursor."
            self._present(failure_text_block(
                f"Failed to resume session from {target_label}: {detail}"
            ))
            self._present()
            return None

        self._clear_prompt_draft()
        await self.state.refresh_preferences(self.host, ttl_sec=0.0)
        self.state.permissions = self.host.settings.permissions
        self.state.workspace_label = self.runtime.context.workspace_label
        self.state.apply_prompt_context(self.runtime)

    async def _archive_resume_row(self, row: "ResumeRow") -> None:
        """归档 Resume picker 中的非当前会话。"""
        current = (self.host.conversation.cid, self.host.conversation.sid)
        if row.key == current:
            raise ValueError("Use /archive to archive the current session and exit.")
        await self.host.conversation.archive(row.cid, row.sid)

    async def _unarchive_resume_row(self, row: "ResumeRow") -> "ResumeRow":
        """恢复 Resume picker 中的 archived 会话。"""
        self.host.conversation.history.unarchive(
            cid=row.cid,
            sid=row.sid,
        )
        return replace(row, status=ResumeSessionStatus.ACTIVE)

    async def _download_missing_tool_service_runtime(
        self,
        command: str,
        *,
        wait_for_completion: bool = True,
        present_on_cancel: bool = True,
    ) -> bool:
        """发现缺失运行时时完成下载并结束当前命令。"""
        context = self.host.service_runtime.require_context()
        if not service_runtime_asset_missing(context):
            return False

        if not await confirm_runtime_download(self.runtime, context):
            if present_on_cancel:
                self._present()
            return True

        self.foreground_tasks.start(
            "Local tool runtime download",
            lambda: download_service_runtime(self.host, context),
            activity_kind="download",
            on_succeeded=lambda _downloaded: render_tool_service_download_result(
                self.host,
                command,
            ),
            on_failed=lambda error: render_tool_service_command_failure(
                self.host,
                command,
                error,
            ),
            on_cancelled=lambda: render_tool_service_interrupted(
                self.host,
                label="Tool service download",
            ),
        )
        if wait_for_completion:
            await self.foreground_tasks.wait()
        return True

    async def _choose_tool_service_mode(
        self,
        *,
        present_on_cancel: bool = True,
        wait_for_download: bool = True,
    ) -> None:
        """选择并应用后续模型轮次使用的本地工具过滤模式。"""
        if not self.host.execution.is_service_linked():
            render_tool_service_notice(
                self.host,
                "Local MCP is not connected",
            )
            return None
        if await self._download_missing_tool_service_runtime(
            command_spec("tool_service_mode").command,
            wait_for_completion=wait_for_download,
            present_on_cancel=present_on_cancel,
        ):
            return None

        current = self.host.execution.tool_profile_for_turn()
        if current is None:
            render_tool_service_notice(
                self.host,
                "Local tool mode is unavailable",
            )
            return None

        selected = await choose_tool_service_profile(self.runtime, current)
        if selected is None:
            if present_on_cancel:
                self._present()
            return None

        self.host.execution.set_service_tool_profile(selected)
        render_tool_service_mode_result(self.host, selected)
        self.state.invalidate_workspace()

    async def _open_tool_service_home(
        self,
        *,
        wait_for_completion: bool = True,
    ) -> None:
        """准备运行时并打开当前已连接的工具服务首页。"""
        if not self.host.execution.is_service_linked():
            render_tool_service_notice(
                self.host,
                "Local MCP is not connected",
            )
            return None
        if await self._download_missing_tool_service_runtime(
            command_spec("tool_service_home").command,
            wait_for_completion=wait_for_completion,
            present_on_cancel=wait_for_completion,
        ):
            return None

        self.foreground_tasks.start(
            "Tool Service Home",
            lambda: open_tool_service_home(self.host),
            on_succeeded=self._finish_tool_service_home,
            on_failed=lambda error: render_tool_service_home_failure(
                self.host,
                error,
            ),
            on_cancelled=lambda: render_tool_service_interrupted(
                self.host,
                label="Tool Service Home",
            ),
        )
        if wait_for_completion:
            await self.foreground_tasks.wait()

    async def dispatch(self, prompt_text: str) -> DispatchAction:
        """处理一项输入并返回会话循环的下一步。"""
        slash_notice = slash_command_notice_message(prompt_text)
        if slash_notice:
            self._present(text_block(slash_notice, BODY_STYLE))
            return DispatchAction.HANDLED

        if ignored_tui_input(prompt_text):
            return DispatchAction.HANDLED

        shell = parse_shell_escape(prompt_text)
        if shell is not None:
            return DispatchAction.USER_SHELL if shell else DispatchAction.HANDLED

        command = prompt_text.strip().lower()

        if command.startswith("/"):
            self._present()

        if matches_command(command, "quit"):
            self.host.lifecycle.request_stop()
            return DispatchAction.EXIT

        if matches_command(command, "archive"):
            try:
                if not await confirm_archive_session(self.runtime):
                    return DispatchAction.HANDLED
                await self.host.conversation.archive_current()
            except Exception as failure:
                message = str(failure).strip()
                if message == "conversation session is not started":
                    message = "A thread must start before it can be archived."
                else:
                    message = (
                        "Failed to archive current thread: "
                        f"{message or type(failure).__name__}"
                    )
                self._present(failure_text_block(
                    message,
                ))
                self._present()
                return DispatchAction.HANDLED
            self.host.lifecycle.request_stop()
            return DispatchAction.EXIT

        resolved = resolve_tui_command(command)
        if resolved is not None and resolved.key == "delete":
            argument = self._command_argument(prompt_text)
            if not argument:
                return await self._delete_current_session()
            parts = argument.split()
            if len(parts) == 2 and parts[0] == "recover":
                try:
                    request_id = normalize_request_id(parts[1])
                except ValueError:
                    self._present(failure_text_block("Invalid deletion request ID."))
                    return DispatchAction.HANDLED
                return await self._wait_for_deletion(request_id, recovery=True)
            self._present(failure_text_block("Usage: /delete [recover <request_id>]"))
            return DispatchAction.HANDLED

        new_command = resolve_tui_command(command)
        if new_command is not None and new_command.key == "new":
            parts = prompt_text.strip().split(maxsplit=1)
            title = parts[1].strip() if len(parts) == 2 else ""
            reset_kwargs = {
                "reason": "command:/new",
                "source": "tui:new",
            }
            if title:
                reset_kwargs["title"] = title
            try:
                await self.host.conversation.reset(**reset_kwargs)
            except Exception as failure:
                self._present(failure_text_block(
                    f"Failed to start a fresh session: {failure}",
                ))
                self._present()
                return DispatchAction.HANDLED
            self._clear_prompt_draft()
            self._present(fragment_block(
                TextSpan("• ", BODY_STYLE),
                TextSpan("New conversation", BRIGHT_STYLE),
            ))
            self._present()
            return DispatchAction.HANDLED

        if new_command is not None and new_command.key == "raw":
            self._apply_raw_command(prompt_text)
            return DispatchAction.HANDLED

        if new_command is not None and new_command.key == "export":
            await export_conversation(
                self.runtime,
                self.host,
                requested_path=self._command_argument(prompt_text),
            )
            return DispatchAction.HANDLED

        if matches_command(command, "shutdown"):
            self.host.service_runtime.request_termination_on_close()
            self.host.lifecycle.request_stop()
            self._present(fragment_block(
                TextSpan("• ", BODY_STYLE),
                TextSpan("Stopping backend runtime.", BRIGHT_STYLE),
            ))
            self._present()
            return DispatchAction.EXIT

        if matches_command(command, "permissions"):
            await self._update_permissions()
            return DispatchAction.HANDLED

        if matches_command(command, "tools"):
            await self._show_tools()
            return DispatchAction.HANDLED

        if matches_command(command, "hooks"):
            await manage_hooks(self.runtime, self.host)
            return DispatchAction.HANDLED

        if new_command is not None and new_command.key == "review":
            if await self._prepare_review(prompt_text):
                return DispatchAction.REVIEW_TURN
            return DispatchAction.HANDLED

        if matches_command(command, "agent"):
            await manage_agents(self.runtime, self.host)
            return DispatchAction.HANDLED

        is_listener_command, listener_action = parse_listener_command(command)

        if is_listener_command:
            if listener_action is None:
                listener_action = await choose_listener_action(
                    self.runtime,
                    self.host,
                )
                if listener_action is None:
                    return DispatchAction.HANDLED
            if listener_action == "status":
                render_listener_status(self.host)
            else:
                self.foreground_tasks.start_listener(listener_action)
                await self.foreground_tasks.wait()
                self.mailbox.bind_listener()
            return DispatchAction.HANDLED

        if matches_command(command, "mailbox"):
            await self.mailbox.open()
            return DispatchAction.HANDLED

        if matches_command(command, "diff"):
            self._start_local_action(self._diff_local_action())
            return DispatchAction.HANDLED

        if matches_command(command, "copy"):
            await copy_last_assistant_reply(self.runtime, self.host)
            return DispatchAction.HANDLED

        if matches_command(command, "skills"):
            await self._choose_skill()
            return DispatchAction.HANDLED

        if matches_command(command, "effort"):
            await self._choose_effort()
            return DispatchAction.HANDLED

        if matches_command(command, "provider"):
            await self._switch_provider()
            return DispatchAction.HANDLED

        if command.startswith("/goal run "):
            parts = prompt_text.strip().split(maxsplit=3)
            try:
                if len(parts) != 4 or not parts[2].isdecimal():
                    raise ValueError("Use /goal run <tokens> <objective>.")
                self._goal = GoalRun(parts[3], int(parts[2]))
            except ValueError as error:
                self._present(text_block(str(error), FAILURE_STYLE))
                return DispatchAction.HANDLED
            return DispatchAction.GOAL_TURN

        if command in ("/queue", "/timeline", "/goal") or command.startswith("/goal "):
            await self._show_thread_task(command)
            return DispatchAction.HANDLED

        if matches_command(command, "ps"):
            await self._show_exec_snapshot(streaming=False)
            return DispatchAction.HANDLED

        if matches_command(command, "stop"):
            self._start_local_action(StreamLocalAction(
                key="stop",
                name="tui stop background terminals",
                factory=lambda: stop_all_exec_sessions(
                    self.runtime,
                    self.host,
                ),
            ))
            return DispatchAction.HANDLED

        if matcher := MODEL_COMMAND_PATTERN.match(prompt_text):
            await self._save_model(matcher)
            return DispatchAction.HANDLED

        if matches_command(command, "preferences"):
            await self._open_preferences()
            return DispatchAction.HANDLED

        if command in {"/web", "/web connect"}:
            await self._open_web(connect=command == "/web connect")
            return DispatchAction.HANDLED

        if matches_command(command, "compact"):
            if self.conversation_compactor is None:
                raise RuntimeError("TUI conversation compactor is required")
            await self.state.refresh_preferences(self.host, ttl_sec=0.0)
            self.foreground_tasks.start(
                "Context compaction",
                lambda: compact_current_conversation(
                    self.host,
                    self.conversation_compactor,
                    pref_config=self.state.pref_config,
                ),
                activity_kind="compact",
                on_succeeded=lambda status: render_compact_result(
                    self.host,
                    status,
                ),
                on_failed=lambda error: render_compact_failure(
                    self.host,
                    error,
                ),
            )
            await self.foreground_tasks.wait()
            return DispatchAction.HANDLED

        if matches_command(command, "fork"):
            self.foreground_tasks.start(
                "Conversation fork",
                lambda: fork_current_conversation(
                    self.host,
                    self.protocol_client,
                ),
                activity_kind="operation",
                on_succeeded=self._finish_conversation_fork,
                on_failed=lambda error: render_fork_failure(
                    self.host,
                    error,
                ),
                on_cancelled=lambda: render_fork_interrupted(self.host),
            )
            await self.foreground_tasks.wait()
            return DispatchAction.HANDLED

        if matches_command(command, "tool_service_link"):
            self.foreground_tasks.start_tool_service_link()
            await self.foreground_tasks.wait()
            self.state.invalidate_workspace()
            return DispatchAction.HANDLED

        if matches_command(command, "tool_service_mode"):
            await self._choose_tool_service_mode()
            return DispatchAction.HANDLED

        if matches_command(command, "tool_service_unlink"):
            unlink_tool_service_runtime(self.host)
            self.state.invalidate_workspace()
            return DispatchAction.HANDLED

        if matches_command(command, "tool_service_home"):
            await self._open_tool_service_home()
            return DispatchAction.HANDLED

        if matches_command(command, "tool_service_stop"):
            if not self.host.execution.is_service_linked():
                render_tool_service_notice(
                    self.host,
                    "Local MCP is not connected",
                )
                return DispatchAction.HANDLED

            self.foreground_tasks.start(
                "Local MCP stop",
                lambda: stop_tool_service_runtime(self.host),
                activity_kind="operation",
                on_succeeded=lambda result: render_tool_service_stop_result(
                    self.host,
                    result,
                ),
                on_failed=lambda error: render_tool_service_stop_failure(
                    self.host,
                    error,
                ),
                on_cancelled=lambda: render_tool_service_interrupted(
                    self.host,
                    label="Local MCP stop",
                ),
            )
            await self.foreground_tasks.wait()
            self.state.invalidate_workspace()
            return DispatchAction.HANDLED

        try:
            is_mcp_command, mcp_action = parse_mcp_command(command)
        except ValueError as error:
            self._present(failure_text_block(str(error)))
            return DispatchAction.HANDLED

        if is_mcp_command:
            await self._dispatch_mcp(mcp_action)
            return DispatchAction.HANDLED

        if matches_command(command, "resume"):
            await self._resume_conversation()
            return DispatchAction.HANDLED

        return DispatchAction.MODEL_TURN

    async def _delete_current_session(self) -> DispatchAction:
        """确认并执行当前会话删除，等待前台清理完整收束。"""
        conversation = self.host.conversation
        target = (
            str(conversation.cid or "").strip(),
            str(conversation.sid or "").strip(),
        )
        if not all(target):
            self._present(failure_text_block(
                "No active session is available to delete.",
            ))
            self._present()
            return DispatchAction.HANDLED

        if not await confirm_delete_session(
            self.runtime,
            cid=target[0],
            sid=target[1],
        ):
            return DispatchAction.HANDLED

        current_target = (
            str(conversation.cid or "").strip(),
            str(conversation.sid or "").strip(),
        )
        if current_target != target:
            self._present(failure_text_block(
                "The session changed while confirmation was open; "
                "nothing was deleted.",
            ))
            self._present()
            return DispatchAction.HANDLED

        return await self._wait_for_deletion(new_request_id("delete"), target=target)

    async def _wait_for_deletion(
        self, request_id: str, *, target: tuple[str, str] | None = None, recovery: bool = False,
    ) -> DispatchAction:
        """等待冻结目标的删除或原请求对账，并展示真实完成边界。"""
        conversation = self.host.conversation
        results: list[SessionDeletionResult] = []

        async def execute() -> SessionDeletionResult:
            """在生命周期入口内再次核验身份，恢复不重发删除请求。"""
            if recovery:
                return await conversation.recover_delete(request_id)
            if target is None:
                raise ValueError("deletion target is required")
            return await conversation.delete_session(*target, request_id)

        def finish(result: SessionDeletionResult) -> None:
            """呈现删除终态并在完整成功时退出。"""
            results.append(result)
            if result.status == "deleted":
                if not recovery or conversation.session_retired:
                    self.host.lifecycle.request_stop()
                else:
                    self._present(text_block("Session deletion recovered. The current session is unchanged.", BODY_STYLE))
                return None
            if result.status == "rejected":
                message = (
                    "The runtime rejected session deletion"
                    f" ({result.code or 'unknown reason'})."
                )
            elif result.status == "unknown":
                message = (
                    "Deletion outcome is unknown. Recover with "
                    f"/delete recover {result.request_id or request_id}"
                )
            elif result.status == "local_failed":
                message = (
                    "The runtime deleted the threads, but history cleanup "
                    "did not finish. Recover with "
                    f"/delete recover {result.request_id or request_id}"
                ) if result.threads_deleted else (
                    "Thread deletion could not be confirmed. "
                    f"Use /delete recover {result.request_id or request_id} to check the saved request."
                )
            elif result.status == "new_unbound":
                message = "No active session is available to delete."
            elif result.status == "not_current":
                message = "The selected session is no longer the current session."
            elif result.status == "already_deleted":
                message = (
                    "This session was already marked deleted; local cleanup "
                    "still needs recovery."
                )
            else:
                message = (
                    "Session deletion did not complete"
                    f" ({result.code or result.status})."
                )
            self._present(failure_text_block(message))
            self._present()

        self.foreground_tasks.start(
            "Delete session",
            execute,
            on_succeeded=finish,
            on_failed=lambda error: self._present(failure_text_block(
                "Deletion did not complete. Check the saved request with "
                f"/delete recover {request_id}",
            )),
            on_cancelled=lambda: self._present(failure_text_block(
                "Deletion was interrupted. The outcome is unknown. "
                f"Recover with /delete recover {request_id}",
            )),
        )
        await self.foreground_tasks.wait()
        if results and results[-1].complete and (not recovery or conversation.session_retired):
            return DispatchAction.EXIT
        return DispatchAction.HANDLED


async def _run_immediate_stream_action(callback: typing.Callable[[], None]) -> None:
    """在统一本地任务生命周期中执行同步命令动作。"""
    callback()


if __name__ == '__main__':
    pass
