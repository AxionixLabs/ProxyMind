# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import math
import typing
from collections import deque
from dataclasses import (
    dataclass,
    replace,
)
from functools import partial
from pathlib import Path

from agent.application.config.skills import SkillSpec
from agent.domain.mcp_elicitation import (
    ElicitationRequest,
    ElicitationResponse,
)
from frontends.tui.features.mcp_elicitation import (
    QuestionAction,
    QuestionInterrupted,
    present_elicitation,
    question_history,
)

from prompt_toolkit.input.base import Input
from prompt_toolkit.output.base import Output

from agent.application.approvals.models import (
    ApprovalDecisionValue,
    ApprovalQueueSnapshot,
    ApprovalRequest,
)
from agent.application.views.context_usage import (
    ContextUsageView,
    SessionExitSnapshot,
)
from agent.application.views.run import FailureView
from agent.ports.conversation import ContextUsageFeed
from agent.protocol.json_value import ThawedJsonValue
from agent.ports import (
    CompactionActivitySource,
    ActivityRuntimePort,
    ActivityStatusKind,
)
from frontends.interaction.contracts import PromptContext
from frontends.terminal.capabilities import (
    DEGRADED_TERMINAL_CAPABILITIES,
    TerminalCapabilities,
)
from frontends.terminal.progress import (
    PassiveTerminalProgress,
    TerminalProgress,
)
from frontends.terminal.text import sanitize_terminal_line
from frontends.tui.rendering.screen.surfaces import context_usage_label
from frontends.tui.contracts.resume import (
    ResumePickerRequest,
    ResumePickerResult,
    ResumeRow,
)
from frontends.tui.contracts.keyboard import TerminalKeyboardBindable
from ..runtime.terminal_stderr import TerminalStderrGuard
from .activity import (
    ActivityLease,
    TuiActivity
)
from .document import (
    SourceBlockRenderer,
    TranscriptCellSource,
    TranscriptBlock,
    TuiBlockKind,
    TuiDocument,
    TuiDocumentState,
    WidthBlockRenderer
)
from .input import TuiInputModel
from .interrupt import (
    InterruptDisposition,
    TuiExitReason
)
from .keymap import (
    TuiRuntimeKeymap,
    binding_labels,
)
from .models import (
    CLOSE_MENU_FOOTER_HINT,
    FragmentBlock,
    MailboxEntry,
    MailboxRunRequest,
    MenuAction,
    MenuActionKind,
    MenuRequest,
    StaticPagerRequest,
    TranscriptBacktrackRequest,
)
from .queued import (
    SteerResolution,
    TuiSubmission,
)
from .screen import TuiScreen
from .styles import (
    failure_text_block,
    info_text_block,
    query_block,
    query_display_block,
    query_preview_block,
)
from .submission import (
    TuiInputClosed,
    TuiInterruptRequested,
    TuiMailboxRunRequested,
    TuiTranscriptBacktrackRequested,
    TuiSubmissionFlow
)
from .task_state import TuiTaskState
from .terminal_input import clear_pending_input
from .view import ViewIdentity
from .viewport import TuiTranscriptViewport
from ..adapters.terminal_context import in_terminal
from ..prompting.commands import (
    resolve_tui_command,
    slash_command_notice_message,
    submission_replaces_query
)
from ..rendering.menu.state import MenuState
from ..rendering.text_sanitize import sanitize_fragment_block
from ..runtime.background import (
    BackgroundTaskManager,
    DeferredBlock,
    DeferredBlockBuffer,
)
from ..runtime.lifecycle import ApplicationLifecycle
from ..runtime.mailbox import MailboxOverlayCoordinator
from ..runtime.resume_picker import ResumePickerCoordinator
from ..runtime.startup import (
    StartupAnimation,
    StartupFinalFrame,
    StartupPresentationQueue
)
from ..runtime.state import (
    ActivityHandoffState,
    CommandLayoutState,
    ProcessCompletionStore
)
from ..runtime.static_pager import StaticPagerCoordinator
from ..runtime.transcript import (
    TranscriptCoordinator,
    TranscriptOverlayCoordinator
)

ModalResult = typing.TypeVar("ModalResult")
_QUESTION_GRACE_SEC = 60
_QUESTION_COUNTDOWN_SEC = 60


@dataclass(slots=True)
class _InlineProcessState(object):
    """保存单个手动 Shell 的等待、稳定块和后台归属状态。"""
    session_id: str
    future: asyncio.Future[typing.Any]
    settled: asyncio.Event
    stable_id: str
    target: TranscriptBlock | None = None
    detached: bool = False


class TuiRuntime(object):
    """协调 TUI Application 生命周期、正文输出和前端交互能力。"""

    def __init__(
        self,
        input_model: TuiInputModel | None = None,
        *,
        input_obj: Input | None = None,
        output_obj: Output | None = None,
        terminal_progress: TerminalProgress | None = None,
        terminal_capabilities: TerminalCapabilities = (
            DEGRADED_TERMINAL_CAPABILITIES
        ),
        keymap: TuiRuntimeKeymap | None = None,
    ) -> None:
        # 外接 MCP 进程可能在输入 Application 启动前创建，并在之后再派生
        # Chromium。隔离必须覆盖整个 TUI runtime，才能让这些后代继承空设备。
        self._terminal_stderr_guard = TerminalStderrGuard.install()
        self.context = PromptContext(model="")
        self._context_usage_feed: ContextUsageFeed | None = None
        self._context_usage_pending = False
        self._unsubscribe_context_usage: typing.Callable[[], None] | None = None
        self.keymap = keymap or TuiRuntimeKeymap.defaults()
        self.input_model = input_model or TuiInputModel(keymap=self.keymap)
        self.input_model.set_keymap(self.keymap)
        self.terminal_capabilities = terminal_capabilities
        self.task_state = TuiTaskState(
            activity_running=lambda: self.activity.active,
        )
        self.document = TuiDocument()
        self._consumed_submission: TuiSubmission | None = None
        self._background_tasks = BackgroundTaskManager(
            lambda error: self._report_runtime_error(
                "Background task failed",
                error,
            ),
        )
        self._background_blocks = DeferredBlockBuffer()
        self._menu_actions: deque[MenuAction] = deque()
        self._menu_action_scheduled: bool = False
        self._running_process_status_label: str = ""
        self._running_user_shell_status_label: str = ""
        self._running_background_shell_status_label: str = ""
        self._inline_process_session_id: str = ""
        self._inline_process_future: asyncio.Future[typing.Any] | None = None
        self._inline_process_settled: asyncio.Event | None = None
        self._inline_process_states: dict[str, _InlineProcessState] = {}
        self._inline_process_start_lock: asyncio.Lock = asyncio.Lock()
        self._background_process_session_ids: set[str] = set()
        self._process_completions = ProcessCompletionStore()
        self._suppressed_process_completions: set[str] = set()
        self._process_routing_settled: asyncio.Event = asyncio.Event()
        self._process_routing_settled.set()
        self._activity_handoff: ActivityHandoffState = ActivityHandoffState()
        self._command_layout: CommandLayoutState = CommandLayoutState()
        self._open_callbacks: list[typing.Callable[[], None]] = []
        self._turn_finished_callbacks: list[typing.Callable[[], None]] = []
        self._startup_presentations = StartupPresentationQueue()
        self._closing: bool = False
        self._directory_trust_preserved_startup_gate: bool = False
        self._modal_depth: int = 0
        self._turn_progress_active: bool = False
        self._turn_output_suppressed: bool = False
        self._interrupt_query: TranscriptBlock | None = None
        self._interrupt_notice: TranscriptBlock | None = None
        self._pending_input_turn: str | None = None
        self._submission_wait: ActivityLease | None = None
        self._approval_session_lock: asyncio.Lock = asyncio.Lock()
        self._approval_session_active: bool = False
        self._approval_activity_sink: (
            typing.Callable[[bool], typing.Awaitable[None]] | None
        ) = None
        self.terminal_progress = (
            terminal_progress or PassiveTerminalProgress()
        )
        self.submissions = TuiSubmissionFlow(
            input_model=self.input_model,
            is_submission_deferred=lambda: self.submission_deferred,
            get_input_buffer=lambda: self.screen.input.buffer,
            append_notice=lambda block: self.append_block(
                block,
                kind="notice",
            ),
            present_interrupt_submission=self._present_interrupt_submission,
            invalidate=self.invalidate,
        )
        self.viewport = TuiTranscriptViewport(
            document=self.document,
            is_application_active=lambda: self.active,
            is_scrollback_deferred=self._native_scrollback_deferred,
            is_full_screen_overlay_active=(
                lambda: (
                    self.screen.transcript_overlay.active
                    or self.screen.mailbox_overlay.active
                    or self.screen.static_pager.active
                    or self.screen.resume_picker.active
                )
            ),
            is_closing=lambda: self._closing,
            get_application=lambda: self.screen.application,
            get_terminal_geometry=self._terminal_geometry,
            get_terminal_width=lambda: self.terminal_width,
            get_available_height=(
                lambda: self.screen.transcript_available_height()
            ),
            get_transcript_fragments=(
                lambda: self.screen.transcript_fragments()
            ),
            get_render_info=lambda: self.screen.transcript_window.render_info,
            get_render_revision=lambda: self.screen.application.render_counter,
            get_open_transcript_label=(
                lambda: self.keymap.open_transcript_label
            ),
            clear_terminal_scrollback=(
                lambda: self.screen.clear_terminal_scrollback()
            ),
            clear_terminal_for_resize_replay=(
                lambda: self.screen.clear_terminal_for_resize_replay()
            ),
            begin_synchronized_output=(
                lambda: self.screen.begin_synchronized_output()
            ),
            end_synchronized_output=(
                lambda: self.screen.end_synchronized_output()
            ),
            report_error=self._report_display_error,
            invalidate=self.invalidate,
        )

        self.screen = TuiScreen(
            input_model=self.input_model,
            document=self.document,
            pending_steers=self.submissions.pending_steers,
            rejected_steers=self.submissions.rejected_steers,
            queued_messages=self.submissions.queued_messages,
            get_context=lambda: self.context,
            get_placeholder_text=lambda: self.submissions.placeholder_text,
            get_submission_deferred=lambda: self.submission_deferred,
            get_turn_running=lambda: self.task_state.turn_running,
            get_queued_submission_text=(
                lambda: self.submissions.queued_submission_text
            ),
            get_presented_submission_ids=lambda: self.submissions.presented_submission_ids,
            get_surface_submission_pending=(
                lambda: self.submissions.surface_submission_pending
            ),
            can_transcript_backtrack=self._can_transcript_backtrack,
            get_transcript_view_row=lambda: self.viewport.view_row,
            accept_input=self.submissions.accept_input,
            on_input_text_changed=self.submissions.on_input_text_changed,
            clear_visible_transcript=self.viewport.clear_visible,
            scroll_transcript_page=self.viewport.scroll_page,
            toggle_raw_output_mode=self.toggle_raw_output_mode,
            toggle_transcript_overlay=self.toggle_transcript_overlay,
            close_mailbox_overlay=self.close_mailbox_overlay,
            close_static_pager=self.close_static_pager,
            open_static_pager=(
                lambda request: self._static_pager.open(
                    request,
                    allow_approval=True,
                )
            ),
            request_resume_preview=self._request_resume_preview,
            request_resume_transcript=self._request_resume_transcript,
            cancel_resume_preview=self._cancel_resume_preview,
            request_transcript_backtrack=(
                self.submissions.enqueue_transcript_backtrack
            ),
            report_missing_transcript_backtrack=(
                self._report_missing_backtrack
            ),
            observe_terminal_geometry=(
                self.viewport.observe_terminal_geometry
            ),
            observe_render_revision=self.viewport.observe_render_revision,
            keymap=self.keymap,
            input_obj=input_obj,
            output_obj=output_obj,
            terminal_capabilities=terminal_capabilities,
        )
        application_input = self.screen.application.input
        if isinstance(application_input, TerminalKeyboardBindable):
            application_input.bind_terminal_output(
                self.screen.application.output,
                terminal_capabilities.identity,
            )
            application_input.bind_terminal_suspend_lifecycle(
                self.screen.prepare_terminal_suspend,
                self.screen.restore_terminal_suspend,
            )
        self.input_model.bind_interrupt(self._handle_input_interrupt)

        self.input_model.bind_history_backtrack(
            self._can_backtrack_history,
            self.open_transcript_backtrack,
            self._can_report_missing_backtrack,
            self._report_missing_backtrack,
        )
        self.input_model.bind_input_layout(self.screen.refresh_input_layout)
        self.input_model.bind_file_search_refresh(self._refresh_file_search_results)

        self.activity = TuiActivity(
            set_renderable=lambda block: self.screen.set_activity_renderable(
                sanitize_fragment_block(block)
            ),
            clear_renderable=self.screen.clear_activity_renderable,
            visual_update=self.screen.visual_update,
            get_width=lambda: self.terminal_width,
            color_level=terminal_capabilities.color_support.effective_level,
        )

        self._application_lifecycle = ApplicationLifecycle(
            self.screen.application,
            clear_pending_input=clear_pending_input,
            finish_input=self.submissions.finish_input,
            reset_synchronized_output=self.screen.reset_synchronized_output,
        )
        self._transcript = TranscriptCoordinator(
            document=self.document,
            viewport=self.viewport,
            overlay=self.screen.transcript_overlay,
            screen=self.screen,
            flush_background_blocks=lambda: self._flush_background_blocks(),
            discard_background_blocks=(
                lambda: self._discard_background_blocks()
            ),
        )
        self._transcript_overlay = TranscriptOverlayCoordinator(
            overlay=self.screen.transcript_overlay,
            viewport=self.viewport,
            screen=self.screen,
            cancel_history_backtrack=(
                lambda: self.input_model.cancel_history_backtrack()
            ),
        )
        self._mailbox_overlay = MailboxOverlayCoordinator(
            overlay=self.screen.mailbox_overlay,
            viewport=self.viewport,
            screen=self.screen,
            cancel_history_backtrack=(
                lambda: self.input_model.cancel_history_backtrack()
            ),
        )
        self._static_pager = StaticPagerCoordinator(
            viewport=self.viewport,
            screen=self.screen,
            cancel_history_backtrack=(
                lambda: self.input_model.cancel_history_backtrack()
            ),
        )
        self._resume_picker = ResumePickerCoordinator(
            viewport=self.viewport,
            screen=self.screen,
            cancel_history_backtrack=(
                lambda: self.input_model.cancel_history_backtrack()
            ),
        )
        self.input_model.bind_shortcut_help(self._open_keyboard_shortcuts)

    @property
    def active(self) -> bool:
        """返回 TUI 应用是否正在运行。"""
        return self._application_lifecycle.active

    @property
    def execution_active(self) -> bool:
        """返回模型轮次是否正在运行。"""
        return self.task_state.turn_running

    @property
    def turn_start_pending(self) -> bool:
        """返回用户输入是否已提交但模型轮次尚未开始。"""
        return self.task_state.turn_start_pending

    @property
    def foreground_active(self) -> bool:
        """返回是否正在等待下一轮开始前的前台屏障。"""
        return self.task_state.foreground_running

    @property
    def submission_deferred(self) -> bool:
        """返回新输入是否需要延迟到下一模型轮次。"""
        return (
            self.task_state.turn_active
            or self.foreground_active
        )

    @property
    def task_running(self) -> bool:
        """返回模型轮次或运行期活动是否正在执行。"""
        return self.task_state.running

    @property
    def terminal_width(self) -> int:
        """返回当前渲染输出的终端列数。"""
        return self.screen.terminal_width

    @property
    def hyperlinks_enabled(self) -> bool:
        """返回动态终端界面是否启用可点击文本链接。"""
        return self.screen.hyperlinks_enabled

    @property
    def terminal_height(self) -> int:
        """返回当前渲染输出的终端行数。"""
        return self.screen.terminal_height

    @property
    def uncertain_steers_active(self) -> bool:
        """返回当前是否存在归属未确认的输入。"""
        return self.submissions.pending_steers.uncertain_active

    @property
    def submit_pending_steers_after_interrupt(self) -> bool:
        """返回当前中断是否会立即提交已有即时输入。"""
        return self.submissions.submit_pending_steers_after_interrupt

    @property
    def turn_output_suppressed(self) -> bool:
        """返回当前轮次是否只消费事件而不再更新可见输出。"""
        return self._turn_output_suppressed

    @property
    def has_pending_attachments(self) -> bool:
        """返回当前是否存在可随空消息发送的附件。"""
        return self.submissions.has_pending_attachments

    @property
    def inline_process_session_id(self) -> str:
        """返回当前在正文中展示的进程会话标识。"""
        return (
            self._inline_process_session_id
            if self._inline_process_future is not None
            else ""
        )

    @property
    def inline_process_session_ids(self) -> tuple[str, ...]:
        """返回仍由 UserShell watcher 管理的全部会话标识。"""
        return tuple(
            state.session_id
            for state in self._inline_process_states.values()
            if not state.detached
        )

    @property
    def background_process_session_ids(self) -> frozenset[str]:
        """返回已由 UserShell watcher 转入后台的会话标识。"""
        return frozenset(self._background_process_session_ids)

    @property
    def command_layout_pending(self) -> bool:
        """返回当前命令结果是否仍等待业务交接完成。"""
        return self._command_layout.pending

    @property
    def directory_trust_active(self) -> bool:
        """返回启动阶段的目录信任界面是否仍在显示。"""
        return self.screen.directory_trust.active

    @property
    def approval_source(self) -> typing.Literal["user"]:
        """声明审批决策来自当前交互用户。"""
        return "user"

    @property
    def startup_gate_active(self) -> bool:
        """返回启动阶段是否仍隐藏主输入画布。"""
        return self.screen.startup_gate_active

    @execution_active.setter
    def execution_active(self, active: bool) -> None:
        """更新模型轮次运行状态。"""
        self.task_state.set_turn_running(active)

    @staticmethod
    def _is_literal_bang_paste(
        submission: TuiSubmission | object,
        value: str,
    ) -> bool:
        """判断展开后的感叹号文本是否仍属于普通粘贴输入。"""
        return bool(
            isinstance(submission, TuiSubmission)
            and submission.literal_bang_paste
            and str(value or "").strip() == submission.value.strip()
        )

    def _terminal_geometry(self) -> tuple[int, int]:
        """通过单次尺寸快照返回物理终端宽高。"""
        return self.screen.output_geometry()

    def _request_resume_preview(
        self,
        row: ResumeRow,
        generation: int,
        width: int,
    ) -> None:
        """把 Screen 的 preview 请求转交给已组合的运行时协作者。"""
        coordinator = getattr(self, "_resume_picker", None)
        if coordinator is not None:
            coordinator.request_preview(row, generation=generation, width=width)

    def _request_resume_transcript(
        self,
        row: ResumeRow,
        generation: int,
        width: int,
    ) -> None:
        """把 Screen 的全屏 transcript 请求转交给运行时协作者。"""
        coordinator = getattr(self, "_resume_picker", None)
        if coordinator is not None:
            coordinator.request_transcript(
                row,
                generation=generation,
                width=width,
            )

    def _cancel_resume_preview(self) -> None:
        """取消 picker 当前的 preview 或 transcript 读取任务。"""
        coordinator = getattr(self, "_resume_picker", None)
        if coordinator is not None:
            coordinator.cancel_preview()

    def _native_scrollback_deferred(self, reflow: bool = False) -> bool:
        """可撤销的用户输入留在可重绘区域，待内核确认再写入原生滚屏。"""
        return bool(
            self._modal_depth > 0
            or self._pending_input_turn is not None
            or self._interrupt_query is not None
            or self._interrupt_notice is not None
            or self.foreground_active
            or self.screen.startup_gate_active
            or (self.screen.menu.active and not reflow)
            or self.screen.resume_picker.active
        )

    def _flush_background_blocks(self) -> None:
        """在流式正文结束后提交已完成的后台摘要。"""
        if self.submission_deferred or self.document.active_block is not None:
            return None

        blocks = self._background_blocks.drain()

        with self.screen.visual_update():
            for deferred in blocks:
                self._append_block(
                    deferred.block,
                    kind="notice",
                    transcript_block=deferred.transcript_block,
                    activity_lease=deferred.activity_lease,
                )

    def _discard_background_blocks(self) -> None:
        """丢弃延迟正文并释放其持有的活动区域。"""
        blocks = self._background_blocks.drain()

        with self.screen.visual_update():
            for deferred in blocks:
                if deferred.activity_lease is not None:
                    self.activity.release(deferred.activity_lease)

    def _report_display_error(self, error: BaseException) -> None:
        """把可恢复的终端展示错误追加为稳定提示。"""
        self._report_runtime_error("Display refresh failed", error)

    def _report_runtime_error(
        self,
        label: str,
        error: BaseException
    ) -> None:
        """把可恢复的运行期错误追加为稳定提示。"""
        if self._closing:
            return None

        error_type = type(error).__name__
        detail = sanitize_terminal_line(str(error))

        description = error_type if not detail else f"{error_type}: {detail}"
        self.queue_background_block(failure_text_block(
            f"{label}: {description}"[:280]
        ))

    def _complete_command_layout(self) -> bool:
        """消费命令结果交接标记并报告是否发生状态变化。"""
        return self._command_layout.consume()

    def _consume_activity_handoff(
        self,
        *,
        deferred: bool
    ) -> ActivityLease | None:
        """消费当前任务等待交接的活动租约。"""
        return self._activity_handoff.consume(
            deferred=deferred,
            freeze=self._freeze_activity_lease,
        )

    def _freeze_activity_lease(self, lease: ActivityLease) -> None:
        """冻结活动租约并隐藏底层布尔返回值。"""
        self.activity.freeze(lease)

    def _can_backtrack_history(self) -> bool:
        """返回主输入区是否可以开始历史编辑选择。"""
        return bool(
            self.active
            and not self.submission_deferred
            and not self.screen.transcript_overlay.active
            and not self.screen.mailbox_overlay.active
            and not self.input_model.shell_mode
            and not self.screen.input.buffer.text
            and not self.has_pending_attachments
            and self.screen.transcript_overlay.has_backtrack_target
        )

    def _can_transcript_backtrack(self) -> bool:
        """返回完整记录是否可以确认历史编辑。"""
        return not self.submission_deferred and not self.has_pending_attachments

    def _can_report_missing_backtrack(self) -> bool:
        """返回主输入区是否可以报告缺少历史编辑目标。"""
        return bool(
            self.active
            and not self.submission_deferred
            and not self.screen.transcript_overlay.active
            and not self.screen.mailbox_overlay.active
            and not self.input_model.shell_mode
            and not self.screen.input.buffer.text
            and not self.has_pending_attachments
            and not self.screen.transcript_overlay.has_backtrack_target
        )

    def _report_missing_backtrack(self) -> None:
        """追加没有可编辑历史消息的提示。"""
        self.queue_background_block(info_text_block(
            "No previous message to edit."
        ))

    def _refresh_process_status(self) -> None:
        """按完成通知优先级刷新专用进程状态行。"""
        self.screen.process_status.set_label(
            self._process_completions.latest_label(
                self._running_process_status_label,
            ),
        )
        self.screen.user_shell_status.set_label(
            self._running_user_shell_status_label,
        )
        self.screen.background_shell_status.set_label(
            self._running_background_shell_status_label,
        )

    def _handle_input_interrupt(self) -> InterruptDisposition:
        """按当前前台交互状态分派输入中断。"""
        if (
            self._inline_process_future is not None
            and not self._inline_process_future.done()
        ):
            if self.submissions.discard_input_draft():
                return InterruptDisposition.DRAFT_DISCARDED
            self.resolve_inline_process("interrupt")
            return InterruptDisposition.CONSUMED

        return self.submissions.interrupt_input()

    def _drain_menu_actions(self) -> None:
        """执行当前批次菜单动作并隔离同步异常。"""
        self._menu_action_scheduled = False
        if self._closing:
            self._menu_actions.clear()
            return None
        while self._menu_actions:
            action = self._menu_actions.popleft()
            if (
                action.session_id is not None
                and not self.screen.menu.session_is_active(action.session_id)
            ):
                continue
            try:
                action.callback()
            except Exception as error:
                self._show_menu_action_failure(action, error)

    def _settle_startup_presentation(self) -> None:
        """跳过动画并提交当前注册的启动最终帧。"""
        presentations = self._startup_presentations.take()
        for presentation in presentations:
            if presentation.final_frame is not None:
                presentation.final_frame()

    def _show_menu_action_failure(
        self,
        action: MenuAction,
        error: BaseException
    ) -> None:
        """把当前会话中的同步菜单异常转换为失败子面板。"""
        if (
            action.session_id is None
            or not self.screen.menu.session_is_active(action.session_id)
        ):
            self._report_runtime_error(action.name, error)
            return None

        error_type = type(error).__name__
        detail = sanitize_terminal_line(str(error))
        description = error_type if not detail else f"{error_type}: {detail}"

        title = (
            "Menu navigation failed"
            if action.kind is MenuActionKind.NAVIGATION
            else "Menu action failed"
        )

        self.push_menu(MenuRequest(
            title=title,
            view_id=f"menu:failure:{action.kind.value}",
            status=sanitize_terminal_line(action.name),
            body=(f"Failed: {description}"[:280],),
            help_text="",
            footer_hint=CLOSE_MENU_FOOTER_HINT,
        ))

    def _append_block(
        self,
        block: FragmentBlock,
        *,
        kind: TuiBlockKind,
        transcript_block: FragmentBlock | None = None,
        source: TranscriptCellSource | None = None,
        raw_text: str | None = None,
        stream_continuation: bool = False,
        display_renderer: WidthBlockRenderer | None = None,
        display_render_width: int | None = None,
        activity_lease: ActivityLease | None = None
    ) -> TranscriptBlock:
        """在当前视觉事务中追加正文并完成相关状态交接。"""
        previous_activity_height = (
            self.screen.activity_layout_height()
            if activity_lease is not None and activity_lease.preserve_title_anchor else None
        )
        appended = self.document.append_block(
            block,
            kind=kind,
            transcript_block=transcript_block,
            source=source,
            raw_text=raw_text,
            stream_continuation=stream_continuation,
            display_renderer=display_renderer,
            display_render_width=display_render_width,
        )

        if activity_lease is not None:
            self.activity.release(activity_lease)
        if appended and previous_activity_height is not None:
            self.screen.preserve_activity_title_spacing(previous_activity_height, block)

        if appended:
            self._complete_command_layout()
            self.screen.transcript_overlay.content_changed()
            self.viewport.content_appended()
        return appended

    def _handoff_inline_process(self) -> None:
        """把当前活动 Shell 固定为稳定块并让下一个 Shell 接管活动位。"""
        session_id = self._inline_process_session_id
        state = self._inline_process_states.get(session_id)
        active_block = self.document.active_block

        if state is not None and active_block is not None:
            state.target = self.commit_active_renderable(
                active_block,
                transcript_block=(
                    self.document.active_transcript_block
                    or active_block
                ),
                stable_id=state.stable_id,
            )

        self._clear_active_inline_process()

    def update_inline_process(
        self,
        block: FragmentBlock,
        *,
        session_id: str | None = None,
        transcript_block: FragmentBlock | None = None,
        gap_before: int | None = None,
    ) -> None:
        """更新正文中的 Shell 执行单元。"""
        normalized = str(
            session_id or self._inline_process_session_id or ""
        ).strip()
        state = self._inline_process_states.get(normalized)
        if state is None:
            return None

        if (
            normalized == self._inline_process_session_id
            and self._inline_process_future is state.future
        ):
            self.set_active_renderable(
                block,
                kind="operation",
                transcript_block=transcript_block,
                gap_before=gap_before,
            )
            return None

        if state.target is not None:
            self.replace_stable_renderable(
                state.target,
                block,
                transcript_block=transcript_block,
            )

    def resolve_inline_process(
        self,
        value: typing.Any = None,
        *,
        session_id: str | None = None,
    ) -> None:
        """提交 Shell 执行单元的动作结果。"""
        normalized = str(
            session_id or self._inline_process_session_id or ""
        ).strip()
        state = self._inline_process_states.get(normalized)
        future = state.future if state is not None else None
        if future is not None and not future.done():
            future.set_result(value)

    def configure_keymap(self, keymap: TuiRuntimeKeymap) -> None:
        """在 Application 启动前替换运行时按键映射。"""
        if self.active:
            raise RuntimeError("cannot configure TUI keymap while running")
        self.screen.set_keymap(keymap)
        self.keymap = keymap

    def configure_scrollback_reflow_line_limit(self, value: int) -> None:
        """配置会话恢复和终端尺寸变化允许回放的最大逻辑行数。"""
        if self.active:
            raise RuntimeError(
                "cannot configure scrollback reflow while TUI is running"
            )
        self.viewport.configure_scrollback_reflow_line_limit(value)

    def configure_raw_output_mode(self, enabled: bool) -> None:
        """在 Application 启动前应用 transcript 的初始渲染模式。"""
        if self.active:
            raise RuntimeError("cannot configure raw output mode while TUI is running")
        self.document.set_raw_output_mode(enabled)

    def set_raw_output_mode(self, enabled: bool) -> bool:
        """切换主 transcript 投影并安排原生滚屏原子重排。"""
        changed = self.document.set_raw_output_mode(enabled)
        if not changed:
            return False
        self.viewport.render_mode_changed()
        return True

    def toggle_raw_output_mode(self) -> None:
        """切换主 transcript 的富文本与纯文本投影。"""
        self.set_raw_output_mode(not self.document.raw_output_mode)

    def set_startup_animation(
        self,
        animation: StartupAnimation,
        *,
        final_frame: StartupFinalFrame | None = None,
    ) -> None:
        """注册在 Application 首帧后播放的一次性启动动画。"""
        if self.active:
            raise RuntimeError("TUI startup animation requires an inactive runtime")
        self._startup_presentations.register(
            animation,
            final_frame=final_frame,
        )

    def bind_pending_attachment_check(
        self,
        check: typing.Callable[[], bool] | None
    ) -> None:
        """绑定或清除待发送附件状态判断。"""
        self.submissions.bind_pending_attachment_check(check)

    def print_exit_summary(self, snapshot: SessionExitSnapshot) -> None:
        """在 TUI 释放终端后打印冻结的用量与会话状态。"""
        if self.active:
            raise RuntimeError("TUI exit summary requires a closed Application")
        self.screen.print_exit_summary(snapshot)

    def add_open_callback(self, callback: typing.Callable[[], None]) -> None:
        """注册主应用首帧完成后的同步回调。"""
        self._open_callbacks.append(callback)
        if self.active:
            callback()

    def add_turn_finished_callback(
        self,
        callback: typing.Callable[[], None],
    ) -> typing.Callable[[], None]:
        """注册轮次收束时执行的同步回调，并返回供订阅方退出时使用的解绑函数。"""
        self._turn_finished_callbacks.append(callback)
        return partial(self._turn_finished_callbacks.remove, callback)

    def set_prompt_context(self, context: PromptContext) -> None:
        """在首帧或输入轮次前更新输入区展示上下文。"""
        previous = self.context
        self.context = context
        workspace_title = context.workspace_label.replace("\\", "/").rstrip("/")
        if workspace_title == "?":
            workspace_title = ""
        elif "/" in workspace_title:
            workspace_title = workspace_title.rsplit("/", 1)[-1]
        self.terminal_progress.set_workspace_title(workspace_title)
        if context != previous:
            self.screen.invalidate()

    def bind_context_usage(self, feed: ContextUsageFeed, *, pending: bool = False) -> None:
        """订阅根会话投影，并在重新绑定或运行时关闭时释放订阅。"""
        if self._context_usage_feed is feed:
            return
        if self._unsubscribe_context_usage is not None:
            self._unsubscribe_context_usage()
        self._context_usage_feed = feed
        self._context_usage_pending = pending
        self._unsubscribe_context_usage = feed.subscribe(self.set_context_usage)

    def set_context_usage(self, view: ContextUsageView) -> None:
        """投影可靠用量，由 screen 判断当前显示模式是否需要重绘。"""
        if view.status != "initial":
            self._context_usage_pending = False
        label = "" if self._context_usage_pending else context_usage_label(view)
        self.screen.set_context_usage_label(label)

    def set_process_status_label(self, label: str) -> None:
        """更新动画区域下方的后台进程摘要。"""
        self._running_process_status_label = str(label or "")
        self._refresh_process_status()

    def set_user_shell_status_label(self, label: str) -> None:
        """更新手动 Shell 后台动画摘要。"""
        self._running_user_shell_status_label = str(label or "")
        self._refresh_process_status()

    def set_background_shell_status_label(self, label: str) -> None:
        """更新全部后台 Shell 的动画摘要。"""
        self._running_background_shell_status_label = str(label or "")
        self._refresh_process_status()

    def retain_process_completion(
        self,
        snapshot: dict[str, typing.Any],
        *,
        label: str
    ) -> None:
        """保存一项需要通过进程面板确认的完成快照。"""
        session_id = str(snapshot.get("session_id") or "").strip()
        if session_id in self._suppressed_process_completions:
            self._suppressed_process_completions.discard(session_id)
            self._process_completions.acknowledge(session_id)
            return None
        if self._process_completions.retain(
            snapshot,
            label=label,
        ):
            self._refresh_process_status()

    def process_completion_snapshots(self) -> tuple[dict[str, typing.Any], ...]:
        """返回尚未确认的后台进程完成快照。"""
        return self._process_completions.snapshots()

    def acknowledge_process_completion(self, session_id: typing.Any) -> None:
        """移除一项已经查看的后台进程完成状态。"""
        if self._process_completions.acknowledge(session_id):
            self._refresh_process_status()

    def suppress_process_completion(self, session_id: str) -> None:
        """登记用户主动停止的会话并移除已经到达的完成摘要。"""
        normalized = str(session_id or "").strip()
        if not normalized:
            return None
        self._suppressed_process_completions.add(normalized)
        if self._process_completions.acknowledge(normalized):
            self._refresh_process_status()

    def consume_suppressed_process_completion(self, session_id: str) -> bool:
        """消费已经完成的主动停止会话抑制标识。"""
        normalized = str(session_id or "").strip()
        if not normalized or normalized not in self._suppressed_process_completions:
            return False
        self._suppressed_process_completions.discard(normalized)
        return True

    def begin_terminal_progress(self) -> None:
        """启动终端窗口的不确定进度。"""
        self._turn_progress_active = True
        self.terminal_progress.begin()

    def end_terminal_progress(self) -> None:
        """清除终端窗口进度。"""
        self._turn_progress_active = False
        self.terminal_progress.clear()

    def update_menu(self, request: MenuRequest) -> None:
        """更新主画布中的菜单或只读面板。"""
        self.screen.menu.update(request)

    def finish_menu(self, value: typing.Any = None) -> None:
        """结束主画布中的菜单或只读面板。"""
        self.screen.menu.finish(value)

    def cancel_menu(self) -> None:
        """取消主画布中的当前菜单或只读面板。"""
        self.screen.menu.cancel()

    def push_menu(self, request: MenuRequest) -> None:
        """在当前菜单上压入子菜单并保留父级状态。"""
        self.discard_pending_submission()
        self.screen.menu.push(request)

    def emit_menu_action(
        self,
        action: typing.Callable[[], None],
        *,
        name: str = "tui menu action",
        kind: MenuActionKind = MenuActionKind.DOMAIN
    ) -> bool:
        """把菜单导航或业务动作排到下一次事件循环。"""
        if self._closing:
            return False
        self._menu_actions.append(MenuAction(
            action,
            name=name,
            session_id=self.screen.menu.active_session_id,
            kind=kind,
        ))
        if not self._menu_action_scheduled:
            self._menu_action_scheduled = True
            asyncio.get_running_loop().call_soon(self._drain_menu_actions)
        return True

    def replace_active_menu_if_id(
        self,
        view_id: str,
        request: MenuRequest,
        *,
        session_id: int | None = None,
    ) -> bool:
        """仅在栈顶菜单标识匹配时刷新内容。"""
        return self.screen.menu.replace_active_if_id(
            view_id,
            request,
            session_id=session_id,
        )

    def replace_present_menu_if_id(
        self,
        view_id: str,
        request: MenuRequest,
        *,
        session_id: int | None = None,
    ) -> bool:
        """刷新栈中仍存在的指定菜单。"""
        return self.screen.menu.replace_present_if_id(
            view_id,
            request,
            session_id=session_id,
        )

    def replace_present_menus_if_id(
        self,
        updates: typing.Iterable[tuple[str, MenuRequest]],
        *,
        session_id: int | None = None,
    ) -> int:
        """在同一会话内原子刷新多个仍存在的菜单 view。"""
        return self.screen.menu.replace_present_many_if_id(
            updates,
            session_id=session_id,
        )

    def dismiss_menu_by_id(
        self,
        view_id: str,
        *,
        session_id: int | None = None,
    ) -> bool:
        """按标识取消菜单及其上方子菜单。"""
        return self.screen.menu.dismiss_view_by_id(
            view_id,
            session_id=session_id,
        )

    def dismiss_menus_by_id(
        self,
        view_ids: typing.Iterable[str],
        *,
        session_id: int | None = None,
    ) -> int:
        """从最浅命中标识开始取消多个菜单层。"""
        return self.screen.menu.dismiss_views_by_id(
            view_ids,
            session_id=session_id,
        )

    def active_menu_session_id(self) -> int | None:
        """返回当前菜单会话标识，供领域 action 绑定生命周期。"""
        return self.screen.menu.active_session_id

    def active_menu_view_identity(self) -> ViewIdentity | None:
        """返回当前菜单 view 的稳定身份快照。"""
        return self.screen.menu.active_view_identity()

    def menu_session_is_active(self, session_id: int) -> bool:
        """判断菜单会话是否仍可接受异步结果。"""
        return self.screen.menu.session_is_active(session_id)

    def show_directory_trust_error(self, message: str) -> None:
        """显示目录信任状态保存失败信息。"""
        self.screen.directory_trust.show_error(message)

    def begin_inline_process(
        self,
        session_id: str,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None,
        gap_before: int | None = None,
    ) -> asyncio.Future[typing.Any]:
        """在正文中创建一个可持续更新的 Shell 执行单元。"""
        normalized = str(session_id or "").strip()
        if not normalized:
            raise ValueError("inline process session_id is required")

        if self._inline_process_future is not None:
            self._handoff_inline_process()

        if normalized in self._inline_process_states:
            raise RuntimeError("inline process session is already active")

        future = asyncio.get_running_loop().create_future()
        settled = asyncio.Event()
        self._inline_process_session_id = normalized
        self._inline_process_future = future
        self._inline_process_settled = settled
        self._inline_process_states[normalized] = _InlineProcessState(
            session_id=normalized,
            future=future,
            settled=settled,
            stable_id=f"inline-process:{normalized}",
        )
        self.discard_pending_submission()
        self.set_active_renderable(
            block,
            kind="operation",
            transcript_block=transcript_block,
            gap_before=gap_before,
        )
        return future

    async def handoff_inline_process(self) -> None:
        """提交当前 Shell 并等待其稳定正文进入终端滚屏区。"""
        if self._inline_process_future is None:
            return None

        self._handoff_inline_process()
        await self.viewport.settle_scrollback()

    async def start_inline_process(
        self,
        session_id: str,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None,
        gap_before: int | None = None,
    ) -> asyncio.Future[typing.Any]:
        """按顺序完成前一 Shell 的交接并创建新的正文执行单元。"""
        async with self._inline_process_start_lock:
            self.viewport.reset_view()
            await self.handoff_inline_process()
            return self.begin_inline_process(
                session_id,
                block,
                transcript_block=transcript_block,
                gap_before=gap_before,
            )

    async def wait_inline_process_settled(
        self,
        session_id: str | None = None,
    ) -> None:
        """等待正文中的 Shell 执行单元完成收束。"""
        normalized = str(
            session_id or self._inline_process_session_id or ""
        ).strip()
        state = self._inline_process_states.get(normalized)
        settled = (
            state.settled
            if state is not None
            else self._inline_process_settled
        )
        if settled is not None:
            await settled.wait()

    def commit_inline_process(
        self,
        block: FragmentBlock,
        *,
        session_id: str | None = None,
        transcript_block: FragmentBlock | None = None,
        retain_for_background: bool = False,
        display_renderer: WidthBlockRenderer | None = None,
        display_render_width: int | None = None,
    ) -> None:
        """把 Shell 执行单元及其宽度重排入口原位提交为稳定正文。"""
        normalized = str(
            session_id or self._inline_process_session_id or ""
        ).strip()
        state = self._inline_process_states.get(normalized)
        if state is None:
            return None

        if (
            normalized == self._inline_process_session_id
            and self._inline_process_future is state.future
        ):
            if self.document.active_kind != "operation":
                raise RuntimeError(
                    "cannot commit an inline process without active output"
                )
            state.target = self.commit_active_renderable(
                block,
                transcript_block=transcript_block,
                stable_id=state.stable_id,
                display_renderer=display_renderer,
                display_render_width=display_render_width,
            )
            self._clear_active_inline_process()
        elif state.target is not None:
            self.replace_stable_renderable(
                state.target,
                block,
                transcript_block=transcript_block,
                display_renderer=display_renderer,
                display_render_width=display_render_width,
            )

        if retain_for_background:
            if not state.settled.is_set():
                state.settled.set()
            return None
        self._settle_inline_process(normalized)

    def replace_stable_renderable(
        self,
        target: TranscriptBlock,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None,
        source: TranscriptCellSource | None = None,
        raw_text: str | None = None,
        display_renderer: WidthBlockRenderer | None = None,
        display_render_width: int | None = None,
        transcript_stable: bool | None = None,
    ) -> bool:
        """在视觉事务中按稳定身份更新已让出尾部的展示块。"""
        with self.screen.visual_update():
            replaced = self.document.replace_stable_block(
                target,
                block,
                transcript_block=transcript_block,
                source=source,
                raw_text=raw_text,
                display_renderer=display_renderer,
                display_render_width=display_render_width,
                transcript_stable=transcript_stable,
            )
            if replaced:
                self.screen.transcript_overlay.content_changed()
                self.viewport.stable_content_changed()
        return replaced

    def _is_model_submission(
        self,
        value: str,
        *,
        literal_bang_paste: bool = False,
    ) -> bool:
        """判断提交是否应进入模型轮次等待交接。"""
        normalized = str(value or "").strip()
        if not normalized:
            return self.has_pending_attachments
        if literal_bang_paste:
            return True
        return not normalized.startswith(("/", "!")) and normalized not in {
            "$",
            "\\",
        }

    def approval_snapshot_changed(
        self,
        snapshot: ApprovalQueueSnapshot,
    ) -> None:
        """把应用层审批快照投影到当前 TUI 表面。"""
        self.screen.approval.snapshot_changed(snapshot)

    def mark_inline_process_background(self, session_id: str) -> None:
        """把已切后台的 UserShell 标记为后台终端。"""
        normalized = str(session_id or "").strip()
        state = self._inline_process_states.get(normalized)
        if state is not None:
            state.detached = True
        if normalized:
            self._background_process_session_ids.add(normalized)

    def append_history_block(
        self,
        block: FragmentBlock,
        *,
        kind: TuiBlockKind = "operation",
        transcript_block: FragmentBlock | None = None,
        source: TranscriptCellSource | None = None,
        raw_text: str | None = None,
        display_renderer: WidthBlockRenderer | None = None,
        display_render_width: int | None = None,
    ) -> None:
        """追加后台完成历史，不改写已经进入原生滚屏的稳定块。"""
        with self.screen.visual_update():
            self.document.append_history_block(
                block,
                kind=kind,
                transcript_block=transcript_block,
                source=source,
                raw_text=raw_text,
                display_renderer=display_renderer,
                display_render_width=display_render_width,
            )
            self.screen.transcript_overlay.content_changed()
            self.viewport.stable_content_changed()
            self._flush_background_blocks()

    def settle_detached_inline_process(self, session_id: str) -> None:
        """释放已完成后台 Shell 的状态而保留其历史块。"""
        normalized = str(session_id or "").strip()
        if normalized:
            self._settle_inline_process(normalized)

    def dismiss_inline_process(self, session_id: str | None = None) -> None:
        """清理未提交的 Shell 执行单元。"""
        normalized = str(
            session_id or self._inline_process_session_id or ""
        ).strip()
        state = self._inline_process_states.get(normalized)
        if state is None:
            return None

        if normalized == self._inline_process_session_id:
            if self.document.active_kind == "operation":
                self.clear_active_renderable()
            self._clear_active_inline_process()
        elif state.target is not None:
            with self.screen.visual_update():
                removed = self.document.remove_stable_block(state.target)
                if removed:
                    self.screen.transcript_overlay.content_changed()
                    self.viewport.stable_content_changed()

        self._settle_inline_process(normalized)

    def _clear_active_inline_process(self) -> None:
        """清除当前活动 Shell 别名而不结束其独立 watcher 状态。"""
        self._inline_process_session_id = ""
        self._inline_process_future = None
        self._inline_process_settled = None

    def _settle_inline_process(self, session_id: str) -> None:
        """释放正文 Shell 执行单元的生命周期状态。"""
        state = self._inline_process_states.pop(session_id, None)
        if state is not None:
            self._background_process_session_ids.discard(session_id)
            if not state.settled.is_set():
                state.settled.set()

        if self._inline_process_session_id == session_id:
            self._clear_active_inline_process()

    def commit_process_result(
        self,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None
    ) -> None:
        """用稳定进程摘要替换刚提交的命令输入。"""
        self.discard_pending_submission()

        self.document.set_active(
            block,
            kind="operation",
            transcript_block=transcript_block,
        )

        self.document.commit_active(block, transcript_block=transcript_block)
        self.screen.transcript_overlay.content_changed()
        self.viewport.stable_content_changed()
        self._flush_background_blocks()

    def start_background_task(
        self,
        coroutine: typing.Coroutine[typing.Any, typing.Any, None],
        *,
        name: str
    ) -> asyncio.Task[None]:
        """启动由 TUI 生命周期管理的后台任务。"""
        return self._background_tasks.start(coroutine, name=name)

    def start_background_session_task(
        self,
        session_id: str,
        coroutine: typing.Coroutine[typing.Any, typing.Any, None],
    ) -> None:
        """为指定进程会话启动唯一的后台监视任务。"""
        self._background_tasks.start_session(session_id, coroutine)

    def cancel_background_session_task(self, session_id: str) -> None:
        """取消指定进程会话的后台监视任务。"""
        self._background_tasks.cancel_session(session_id)

    def queue_background_block(
        self,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None
    ) -> None:
        """在不打断流式正文的边界提交后台摘要。"""
        transcript_block = transcript_block or block
        if (
            self.execution_active
            or self.document.active_block is not None
            or self.screen.menu.active
        ):
            lease = self._consume_activity_handoff(deferred=True)
            self._background_blocks.append(DeferredBlock(
                block=block,
                transcript_block=transcript_block,
                activity_lease=lease,
            ))
            return None

        self.append_block(
            block,
            kind="notice",
            transcript_block=transcript_block,
        )

    def append_block(
        self,
        block: FragmentBlock,
        *,
        kind: TuiBlockKind = "system",
        transcript_block: FragmentBlock | None = None,
        source: TranscriptCellSource | None = None,
        raw_text: str | None = None,
        stream_continuation: bool = False,
        display_renderer: WidthBlockRenderer | None = None,
        display_render_width: int | None = None
    ) -> None:
        """向会话内容追加一个稳定展示块。"""
        if (
            self.execution_active and self._pending_input_turn is not None
            and isinstance(source, FailureView) and source.input_rejected
        ):
            # 拒收通知与撤回回显、恢复草稿共用轮末刷新，避免先显示一次带有原消息的错误帧。
            lease = self._consume_activity_handoff(deferred=True)

            def finish_rejection() -> None:
                """保留原始投影与宽度渲染器，窗口缩放时可重新折行。"""
                unsubscribe()
                self._append_block(
                    block, kind=kind, transcript_block=transcript_block, source=source, raw_text=raw_text,
                    stream_continuation=stream_continuation, display_renderer=display_renderer,
                    display_render_width=display_render_width, activity_lease=lease,
                )

            unsubscribe = self.add_turn_finished_callback(finish_rejection)
            return
        with self.screen.visual_update():
            self._append_block(
                block,
                kind=kind,
                transcript_block=transcript_block,
                source=source,
                raw_text=raw_text,
                stream_continuation=stream_continuation,
                display_renderer=display_renderer,
                display_render_width=display_render_width,
                activity_lease=self._consume_activity_handoff(
                    deferred=False,
                ),
            )

    def replace_transcript(self, blocks: typing.Iterable[TranscriptBlock]) -> None:
        """用恢复内容替换当前记录并重置终端视口。"""
        self._transcript.replace(blocks)

    def discard_pending_submission(self) -> None:
        """清理由命令分派结束后仍未接管的暂存输入。"""
        if self.document.discard_submission():
            self.invalidate()

    def begin_command_layout(self) -> None:
        """标记命令结果开始接管当前活动区域。"""
        self._command_layout.begin()
        self._process_routing_settled.clear()

    def cancel_command_layout(self) -> None:
        """取消当前命令结果的业务交接标记。"""
        self._command_layout.cancel()
        self._process_routing_settled.set()

    def finish_command_layout(self, *, force: bool = False) -> None:
        """结束命令结果交接并请求一次当前帧重绘。"""
        with self.screen.visual_update():
            completed = self._complete_command_layout()
            if force and not completed:
                completed = True
            if completed:
                self.invalidate()
        self.cancel_command_layout()

    def activity_handoff(
        self,
        kind: ActivityStatusKind | None,
        *,
        preserve_wait_timing: bool = False,
        preserve_title_anchor: bool = False,
    ) -> contextlib.AbstractContextManager[None]:
        """让当前任务的首个可见结果接管指定活动区域。"""

        @contextlib.contextmanager
        def transaction() -> typing.Iterator[None]:
            lease = (
                self.activity.lease(
                    kind, preserve_wait_timing=preserve_wait_timing,
                    preserve_title_anchor=preserve_title_anchor,
                )
                if kind is not None else None
            )
            deferred = bool(
                self.execution_active
                or self.document.active_block is not None
            )

            if lease is not None and deferred:
                with self.screen.visual_update():
                    self.activity.freeze(lease)

            with self._activity_handoff.bind(
                lease,
                deferred=deferred,
            ) as handoff:
                try:
                    yield
                finally:
                    if lease is not None and not handoff.consumed:
                        with self.screen.visual_update():
                            self.activity.release(lease)

        return transaction()

    def replace_input_text(
        self,
        text: str,
        *,
        selected_skill: bool = False
    ) -> None:
        """替换主输入内容并把光标移动到末尾。"""
        value = str(text)

        buffer = self.screen.input.buffer
        self.input_model.clear_selected_skill()
        buffer.text = value
        buffer.cursor_position = len(value)

        if selected_skill:
            self.input_model.confirm_selected_skill(buffer)

        self.input_model.notify_input_layout()
        self.invalidate()

    def open_skill_search(self) -> None:
        """在主输入框中放入 `@` 并打开原生 skill 补全。"""
        self.input_model.open_skill_search(self.screen.input.buffer)
        self.invalidate()

    def bind_submitted_turn(
        self,
        turn_id: str,
        prompt: str,
        *,
        has_attachments: bool = False,
        attachment_labels: typing.Iterable[str] = ()
    ) -> bool:
        """把最近提交的用户正文关联到即将执行的模型轮次。"""
        if self._pending_input_turn == turn_id:
            return True
        changed = self.document.bind_latest_user_turn(
            turn_id,
            prompt,
        )

        if not changed and has_attachments:
            labels = [
                label
                for value in attachment_labels
                if (label := str(value or "").strip())
            ]

            summary = ", ".join(labels) or "attachment"

            self.append_block(
                query_block(f"[Attachment: {summary}]"),
                kind="user",
            )

            changed = self.document.bind_latest_user_turn(
                turn_id,
                prompt,
            )

        if changed:
            self._pending_input_turn = turn_id
            self.screen.transcript_overlay.content_changed()
        return changed

    def confirm_submitted_input(self, turn_id: str) -> None:
        """轮次启动后，放行对应用户输入的原生滚屏。"""
        if self._pending_input_turn == turn_id:
            self._pending_input_turn = None
            self.viewport.schedule_scrollback_flush()

    def retract_rejected_input(self, turn_id: str) -> None:
        """仅撤回明确未送达的用户输入，保留错误说明和其他轮次。"""
        self.screen.synchronize_next_render()
        self._pending_input_turn = None
        target = next((
            block for block in reversed(self.document.blocks)
            if block.kind == "user" and block.turn_id == turn_id
        ), None)
        if target is not None and self.document.remove_stable_block(target):
            self.screen.transcript_overlay.content_changed()
            self.viewport.stable_content_changed()

    def append_submitted_query(
        self,
        prompt: str,
        turn_id: str,
        *,
        max_display_rows: int = 8,
        attachments: typing.Iterable[
            typing.Mapping[str, ThawedJsonValue]
        ] | None = None,
        extras: typing.Mapping[str, ThawedJsonValue] | None = None,
    ) -> bool:
        """把已通过命令分派的用户输入和载荷作为单次视觉事务提交。"""
        value = str(prompt)
        if not value.strip():
            return False

        width = self.terminal_width
        transcript = query_block(value, command_aware=False)

        renderer = partial(
            query_preview_block,
            value,
            transcript_key=self.keymap.open_transcript_label,
            max_rows=max_display_rows,
        )
        display = renderer(width)

        with self.screen.visual_update():
            self.viewport.reset_view()
            self._append_block(
                display,
                kind="user",
                transcript_block=transcript,
                raw_text=value,
                display_renderer=renderer,
                display_render_width=width,
            )
            if not self.document.bind_latest_user_turn(turn_id, value):
                raise RuntimeError("submitted query could not be bound")
            if (
                attachments is not None
                or extras is not None
            ) and not self.document.bind_turn_payload(
                turn_id,
                attachments=attachments,
                extras=extras,
            ):
                raise RuntimeError("submitted query payload could not be bound")
            self.screen.synchronize_next_render()
            self.screen.transcript_overlay.content_changed()

        return True

    def append_interrupt_notice(self, block: FragmentBlock) -> None:
        """在旧轮收尾处记录中断提示，保留定位点直到输入归属对账结束。"""
        with self.screen.visual_update():
            notice = self._append_block(block, kind="notice")
            if self.execution_active:
                self._interrupt_notice = notice

    def _present_interrupt_submission(self, submission: TuiSubmission | None) -> None:
        """立即展示中断后的待执行问题，并按输入对账结果原位更新。"""
        with self.screen.visual_update():
            previous = self._interrupt_query
            if submission is None:
                self._cancel_submission_wait()
                if previous is None:
                    return
                self.document.remove_stable_block(previous)
                self._interrupt_query = None
            else:
                self._turn_output_suppressed = True
                self.activity.finish_tool_presentations("")
                active = self.document.active_block
                if active is not None:
                    self.commit_active_renderable(
                        active,
                        transcript_block=self.document.active_transcript_block,
                        raw_text=self.document.active_raw_text,
                        source=self.document.active_source,
                        display_renderer=self.document.active_display_renderer,
                        display_render_width=self.document.active_display_render_width,
                    )
                value = submission.value
                if not value.strip() and submission.attachments:
                    labels = [
                        label for item in submission.attachments
                        if (label := str(item.get("filename") or item.get("name") or "").strip())
                    ]
                    value = f"[Attachment: {', '.join(labels) or 'attachment'}]"
                renderer = partial(query_display_block, value)
                width = self.terminal_width
                block = renderer(width)
                transcript = query_block(value, command_aware=False)
                if previous is None:
                    self._interrupt_query = self.document.append_block(
                        block, kind="user", transcript_block=transcript,
                        raw_text=value, display_renderer=renderer,
                        display_render_width=width,
                        stable_id=submission.client_message_id,
                    )
                    self.viewport.reset_view()
                    self._submission_wait = self.activity.handoff_wait()
                else:
                    if not self.document.replace_stable_block(
                        previous, block, transcript_block=transcript,
                        raw_text=value, display_renderer=renderer,
                        display_render_width=width,
                    ):
                        raise RuntimeError("interrupt query is missing from the document")
                    self._interrupt_query = next(
                        item for item in self.document.blocks
                        if item.stable_id == previous.stable_id
                    )
            self.screen.transcript_overlay.content_changed()
            self.viewport.stable_content_changed()
            self.screen.synchronize_next_render()

    @property
    def submission_wait_pending(self) -> bool:
        """返回是否由已上屏输入持有等待动画，直到新轮实际接管。"""
        return self._submission_wait is not None

    def adopt_submission_wait(self) -> None:
        """把等待槽交给新轮表面，保留当前帧、相位和累计时间。"""
        self._submission_wait = None

    def _cancel_submission_wait(self) -> None:
        """撤销待执行输入拥有的等待槽，不清除后续活动。"""
        lease = self._submission_wait
        self._submission_wait = None
        if lease is not None:
            self.activity.release(lease)

    def append_turn_input(
        self,
        turn_id: str,
        submission: TuiSubmission
    ) -> bool:
        """把采样边界接纳的用户输入追加到当前逻辑轮次。"""
        visible = submission.visible_text.strip()

        display_text = (
            visible
            if submission.shell_mode
            else submission.value.strip()
        )
        if not display_text and submission.attachments:
            labels = [
                label
                for item in submission.attachments
                if (
                    label := str(
                        item.get("filename") or item.get("name") or ""
                    ).strip()
                )
            ]
            display_text = f"[Attachment: {', '.join(labels) or 'attachment'}]"

        if not display_text:
            return False

        width = self.terminal_width
        transcript = query_block(display_text, command_aware=False)
        renderer = partial(query_display_block, display_text)

        interrupt_notice = self._interrupt_notice
        interrupt_query = self._interrupt_query
        if interrupt_notice is not None:
            self.document.remove_stable_block(interrupt_notice)
        if interrupt_query is not None:
            self.document.remove_stable_block(interrupt_query)

        self.append_block(
            renderer(width),
            kind="user",
            transcript_block=transcript,
            raw_text=display_text,
            display_renderer=renderer,
            display_render_width=width,
        )

        if not self.document.bind_latest_user_turn(turn_id, submission.value):
            raise RuntimeError("accepted turn input could not be bound")

        if not self.bind_turn_payload(
            turn_id,
            attachments=submission.attachments,
            extras=submission.extras,
        ):
            raise RuntimeError("accepted turn input payload could not be bound")

        if interrupt_notice is not None:
            self._interrupt_notice = self.document.append_block(
                interrupt_notice.display_block, kind="notice",
                transcript_block=interrupt_notice.transcript_block,
            )
        if interrupt_query is not None:
            self._interrupt_query = self.document.append_block(
                interrupt_query.display_block, kind="user",
                transcript_block=interrupt_query.transcript_block,
                raw_text=interrupt_query.raw_text,
                display_renderer=interrupt_query.display_renderer,
                display_render_width=interrupt_query.display_render_width,
                stable_id=interrupt_query.stable_id,
            )
        if interrupt_notice is not None or interrupt_query is not None:
            self.screen.transcript_overlay.content_changed()
            self.viewport.stable_content_changed()

        return True

    def apply_transcript_backtrack(
        self,
        request: TranscriptBacktrackRequest
    ) -> bool:
        """截断已分叉的本地正文并恢复选中的用户输入。"""
        document_state: TuiDocumentState = self.document.capture_state()

        buffer = self.screen.input.buffer
        input_text = buffer.text
        input_cursor = buffer.cursor_position
        view_row = self.viewport.view_row

        try:
            if not self.document.truncate_before_turn(request.turn_id):
                return False

            self.replace_input_text(request.prompt)
            self.viewport.reset_view()
            self.screen.transcript_overlay.content_changed()
            self.screen.clear_terminal_scrollback()
            self.viewport.stable_content_changed()
            self.viewport.clear_restored_history_notice()
            return True

        except BaseException:
            self.viewport.pause_scrollback()
            self.document.restore_state(document_state)

            buffer.text = input_text
            buffer.cursor_position = min(input_cursor, len(input_text))

            self.viewport.view_row = view_row

            with contextlib.suppress(Exception):
                self.screen.transcript_overlay.content_changed()

            self.invalidate()
            raise

    def can_apply_transcript_backtrack(
        self,
        request: TranscriptBacktrackRequest
    ) -> bool:
        """判断历史编辑请求是否可在当前稳定正文上提交。"""
        return self.document.can_truncate_before_turn(request.turn_id)

    def bind_turn_payload(
        self,
        turn_id: str,
        *,
        attachments: typing.Iterable[typing.Mapping[str, typing.Any]] | None = None,
        extras: typing.Mapping[str, typing.Any] | None = None
    ) -> bool:
        """把实际模型请求载荷关联到已绑定的用户轮次。"""
        changed = self.document.bind_turn_payload(
            turn_id,
            attachments=attachments,
            extras=extras,
        )

        if changed:
            self.screen.transcript_overlay.content_changed()
        return changed

    def set_active_renderable(
        self,
        block: FragmentBlock,
        *,
        kind: TuiBlockKind = "assistant",
        transcript_block: FragmentBlock | None = None,
        source: TranscriptCellSource | None = None,
        raw_text: str | None = None,
        stream_continuation: bool = False,
        gap_before: int | None = None,
        display_renderer: WidthBlockRenderer | None = None,
        display_render_width: int | None = None,
    ) -> bool:
        """替换当前流式展示块，活动区域由 Turn 表面协调器独立投影。"""
        with self.screen.visual_update():
            return self._transcript.set_active(
                block,
                kind=kind,
                transcript_block=transcript_block,
                source=source,
                raw_text=raw_text,
                stream_continuation=stream_continuation,
                gap_before=gap_before,
                display_renderer=display_renderer,
                display_render_width=display_render_width,
            )

    def invalidate(self) -> None:
        """请求重新绘制当前稳定画布。"""
        self.screen.invalidate()

    def refresh_skills(self, cwd: str, skills: tuple[SkillSpec, ...]) -> None:
        """只更新当前工作区的技能，保留正在编辑的输入和光标。"""
        if self._closing or self.input_model.workspace_root != Path(cwd):
            return
        self.input_model.set_skills(skills)
        self.invalidate()

    def _refresh_file_search_results(self) -> None:
        """在当前事件循环应用搜索快照，忽略屏幕退出后的结果。"""
        if self._closing or not self.screen.application.is_running:
            return
        buffer = self.screen.input.buffer
        self.input_model.sync_completion_menu(buffer)
        self.input_model.notify_input_layout()
        self.invalidate()

    def toggle_transcript_overlay(self) -> None:
        """切换完整会话记录并协调原生滚屏任务。"""
        self._transcript_overlay.toggle()

    def set_mailbox_entries(
        self,
        entries: typing.Iterable[MailboxEntry],
        *,
        listener_active: bool
    ) -> None:
        """把远端请求快照同步到静态收件箱画面。"""
        self._mailbox_overlay.update(
            entries,
            listener_active=listener_active,
        )

    def mailbox_entries(self) -> tuple[MailboxEntry, ...]:
        """返回已经过终端文本过滤的收件箱展示快照。"""
        return self._mailbox_overlay.entries

    def enqueue_mailbox_run(
        self,
        message_id: str,
        *,
        automatic: bool
    ) -> None:
        """把一条收件箱执行请求投递到 TUI 主输入事件队列。"""
        self.submissions.message_queue.put_nowait(MailboxRunRequest(
            message_id=str(message_id),
            automatic=automatic,
        ))

    def close_mailbox_overlay(self) -> None:
        """关闭全屏消息详情并恢复等待中的菜单流程。"""
        self._mailbox_overlay.close()

    def open_static_pager(
        self,
        request: StaticPagerRequest,
        *,
        allow_approval: bool = False,
    ) -> bool:
        """打开只读全屏静态页面。"""
        if self._closing:
            return False
        return self._static_pager.open(
            request,
            allow_approval=allow_approval,
        )

    def _open_keyboard_shortcuts(self) -> None:
        """打开由当前运行时按键快照生成的只读快捷键页面。"""
        lines: list[tuple[tuple[str, str], ...]] = []
        current_context = ""
        for action in self.keymap.actions():
            context, _, name = action.action_id.partition(".")
            label = binding_labels(action.bindings)
            if not label:
                continue
            if context != current_context:
                if lines:
                    lines.append(())
                lines.append((("class:static-pager.heading", context.title()),))
                current_context = context
            lines.append((
                ("class:static-pager.key", f"{label:<18}"),
                ("class:static-pager.text", name.replace("_", " ")),
            ))
        lines.extend((
            (),
            (("class:static-pager.heading", "Safety"),),
            (
                ("class:static-pager.key", f"{'Ctrl+C':<18}"),
                (
                    "class:static-pager.text",
                    "press twice within 2s to exit; any other key cancels",
                ),
            ),
        ))
        self.open_static_pager(StaticPagerRequest(
            title="Keyboard shortcuts",
            lines=tuple(lines),
        ))

    def close_static_pager(self) -> None:
        """关闭只读全屏静态页面。"""
        self._static_pager.close()

    def open_transcript_backtrack(self) -> None:
        """从主输入区打开完整记录并选择最近用户轮次。"""
        self._transcript_overlay.open_backtrack()

    def commit_active_renderable(
        self,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None,
        source: TranscriptCellSource | None = None,
        raw_text: str | None = None,
        source_renderer: SourceBlockRenderer | None = None,
        source_render_width: int | None = None,
        display_renderer: WidthBlockRenderer | None = None,
        display_render_width: int | None = None,
        stable_id: str | None = None,
        transcript_stable: bool = True,
    ) -> TranscriptBlock:
        """把当前动态正文替换为同位置的稳定块。"""
        return self._transcript.commit_active(
            block,
            transcript_block=transcript_block,
            source=source,
            raw_text=raw_text,
            source_renderer=source_renderer,
            source_render_width=source_render_width,
            display_renderer=display_renderer,
            display_render_width=display_render_width,
            stable_id=stable_id,
            transcript_stable=transcript_stable,
        )

    def commit_active_stream_prefix(
        self,
        block: FragmentBlock,
        *,
        raw_text: str,
        source_renderer: SourceBlockRenderer | None = None,
        source_render_width: int | None = None
    ) -> None:
        """提交流式正文的稳定前缀并继续保留当前执行周期。"""
        self._transcript.commit_stream_prefix(
            block,
            raw_text=raw_text,
            source_renderer=source_renderer,
            source_render_width=source_render_width,
        )

    def clear_active_renderable(self) -> None:
        """清空当前流式展示块。"""
        self._transcript.clear_active()

    def begin_interrupt_settlement(self) -> None:
        """登记中断意图，保留活动 Turn 和未确认输入的展示。"""
        with self.screen.visual_update():
            self.submissions.begin_interrupt_settlement()
            self.invalidate()

    def prepare_interrupted_presentation(self) -> None:
        """同步撤下旧轮正文和动画，抑制后续事件但保留权威终态屏障。"""
        with self.screen.visual_update():
            self._turn_output_suppressed = True
            self.activity.hide_wait()
            self.activity.clear_turn_hooks()
            self._transcript.clear_active_for_interrupt()
            self.invalidate()

    def finish_interrupted_presentation(self) -> None:
        """收束旧轮活动展示，保留已经上屏的待执行问题。"""
        with self.screen.visual_update():
            self._turn_output_suppressed = True
            self.activity.finish_tool_presentations("")
            self.activity.clear_turn_hooks()
            self._transcript.clear_active()
            if not self.submission_wait_pending:
                self.activity.finish_wait()
            self.invalidate()

    def set_execution_active(self, active: bool) -> None:
        """更新模型轮次执行状态并切换输入区布局。"""
        was_active = self.execution_active

        active = bool(active)

        with self.screen.visual_update():
            if active and not was_active:
                self._turn_output_suppressed = False
            if not active and self._interrupt_query is None:
                self._cancel_submission_wait()
                self.activity.finish_wait()
            self.execution_active = active
            if not self.execution_active:
                self._pending_input_turn = None
                self.activity.clear_turn_hooks()
                self._interrupt_notice = None
                if was_active:
                    for callback in tuple(self._turn_finished_callbacks):
                        callback()
                self.submissions.clear_queued_submission_marker()
                self._flush_background_blocks()

            self.invalidate()

        if not self.execution_active:
            self.viewport.schedule_scrollback_flush()

    def set_turn_start_pending(self, pending: bool) -> None:
        """更新已提交但尚未开始的模型轮次状态。"""
        self.task_state.set_turn_start_pending(pending)
        if not pending and not self.execution_active and self._interrupt_query is None:
            self._pending_input_turn = None
            self._cancel_submission_wait()

    def set_foreground_active(self, active: bool) -> None:
        """更新下一轮开始前的前台屏障状态。"""
        self.task_state.set_foreground_running(active)

        if not self.submission_deferred:
            self.submissions.clear_queued_submission_marker()
            self._flush_background_blocks()
            self.viewport.schedule_scrollback_flush()

        self.invalidate()

    def bind_interrupt_handler(
        self,
        handler: typing.Callable[[], InterruptDisposition] | None
    ) -> None:
        """绑定或清除当前可中断生命周期的取消函数。"""
        self.submissions.bind_interrupt_handler(handler)

    def bind_copy_last_response_handler(
        self,
        handler: typing.Callable[[], None],
    ) -> None:
        """绑定 Ctrl+O 使用的最近整体回复复制动作。"""
        self.input_model.bind_copy_last_response(handler)

    def bind_reasoning_effort_shortcuts(
        self,
        *,
        decrease: typing.Callable[[], None],
        increase: typing.Callable[[], None],
    ) -> None:
        """绑定主输入区使用的会话级推理强度调整动作。"""
        self.input_model.bind_reasoning_effort_shortcuts(
            decrease=decrease,
            increase=increase,
        )

    def bind_stream_command_handler(
        self,
        handler: typing.Callable[[str], bool] | None
    ) -> None:
        """绑定或清除忙碌期间的命令分派函数。"""
        self.submissions.bind_stream_command_handler(handler)

    def bind_turn_input_handler(
        self,
        handler: typing.Callable[[TuiSubmission, bool], bool] | None
    ) -> None:
        """绑定或清除活动模型轮次的输入接管函数。"""
        self.submissions.bind_turn_input_handler(handler)

    def bind_queued_restore_handler(
        self,
        handler: typing.Callable[[TuiSubmission], None] | None
    ) -> None:
        """绑定或清除取回队列消息时的结构化草稿恢复。"""
        self.submissions.bind_queued_restore_handler(handler)

    def restore_interrupted_submissions(self) -> bool:
        """按中断按键意图提交即时输入或恢复普通遗留输入。"""
        return self.submissions.restore_interrupted_submissions()

    def clear_pending_steer_interrupt_intent(self) -> None:
        """清除未形成中断终态的 Esc 即时提交意图。"""
        self.submissions.clear_pending_steer_interrupt_intent()

    def begin_recovery_gate(self) -> None:
        """阻止草稿在恢复检查完成前进入执行队列。"""
        self.submissions.begin_recovery_gate()

    def finish_recovery_gate(self, *, submit_draft: bool) -> None:
        """解除恢复门并提交已获准继续的当前草稿。"""
        self.submissions.finish_recovery_gate(submit_draft=submit_draft)

    async def wait_for_recovery_submit(self) -> None:
        """等待恢复期间的提交重试或会话退出。"""
        await self.submissions.wait_for_recovery_submit()

    def defer_submission(
        self,
        submission: TuiSubmission
    ) -> None:
        """把用户主动排队的结构化输入保留到后续轮次。"""
        self.submissions.defer_submission(submission)

    def defer_rejected_steer(self, submission: TuiSubmission) -> None:
        """把未消费的即时输入保留到下一轮优先重试。"""
        self.submissions.defer_rejected_steer(submission)

    def discard_rejected_steer(
        self,
        client_message_id: str
    ) -> TuiSubmission | None:
        """移除已经由当前轮次确认消费的即时输入重试项。"""
        return self.submissions.discard_rejected_steer(client_message_id)

    def track_pending_steer(self, submission: TuiSubmission) -> None:
        """展示一条等待当前轮次接收的输入。"""
        self.submissions.track_pending_steer(submission)

    def next_local_steer(
        self,
        client_message_ids: tuple[str, ...],
    ) -> TuiSubmission | None:
        """返回指定内核轮次最早一条尚未发送的输入。"""
        return self.submissions.next_local_steer(client_message_ids)

    def mark_pending_steer_sent(self, client_message_id: str) -> None:
        """把一条本地 steer 标记为已发送待确认。"""
        self.submissions.mark_pending_steer_sent(client_message_id)

    def pending_steer_sent_ids(
        self,
        client_message_ids: tuple[str, ...],
    ) -> tuple[str, ...]:
        """返回指定内核轮次需要对账的已发送输入标识。"""
        return self.submissions.pending_steer_sent_ids(client_message_ids)

    def advance_pending_steers(
        self,
        client_message_ids: tuple[str, ...],
        *,
        settled: bool,
    ) -> SteerResolution:
        """进入 continuation 并裁决上一轮的输入。"""
        return self.submissions.advance_pending_steers(
            client_message_ids,
            settled=settled,
        )

    def close_pending_steers(
        self,
        client_message_ids: tuple[str, ...],
        *,
        settled: bool,
        committed_ids: tuple[str, ...] = (),
        retry_ids: tuple[str, ...] = (),
    ) -> SteerResolution:
        """关闭指定内核轮次的输入账本并返回恢复决议。"""
        return self.submissions.close_pending_steers(
            client_message_ids,
            settled=settled,
            committed_ids=committed_ids,
            retry_ids=retry_ids,
        )

    def resolve_pending_steer(
        self,
        client_message_id: str,
    ) -> TuiSubmission | None:
        """停止展示一条已经完成归属转换的输入。"""
        return self.submissions.resolve_pending_steer(client_message_id)

    def retain_uncertain_steer(self, submission: TuiSubmission) -> None:
        """保留一条不得自动重试的未确认输入。"""
        self.submissions.retain_uncertain_steer(submission)

    def consume_submission_payload(self) -> TuiSubmission | None:
        """读取最近一项输入携带的附件和扩展字段。"""
        submission = self._consumed_submission
        self._consumed_submission = None
        return submission

    def consume_exit_request(self) -> TuiExitReason | None:
        """消费并返回主输入区是否已请求退出。"""
        return self.submissions.consume_exit_request()

    async def wait_for_exit_request(self) -> None:
        """等待当前会话显式退出，供活动任务结束本地观察。"""
        await self.submissions.wait_for_exit_request()

    def begin_startup_gate(self) -> None:
        """激活启动阶段独占画布并阻止主输入。"""
        self.screen.set_startup_gate(True)

    async def _exit_application(self, *, erase: bool) -> None:
        """结束当前应用任务并按需清除画布。"""
        await self._application_lifecycle.stop(erase=erase)

    async def _play_startup_animation(self) -> None:
        """播放并清除当前注册的启动动画。"""
        presentations = self._startup_presentations.take()
        for presentation in presentations:
            await presentation.animation()

    async def _finish_approval_session(self) -> None:
        """在整批审批完成后恢复等待状态。"""
        if not self._approval_session_active:
            return None

        self._approval_session_active = False
        if self._approval_activity_sink is not None:
            await self._approval_activity_sink(False)
        if self._closing:
            return None
        if self._turn_progress_active:
            self.terminal_progress.begin()
        else:
            self.terminal_progress.clear()

    async def read_message(
        self,
        context: PromptContext
    ) -> str:
        """更新输入上下文并按提交顺序读取下一条消息。"""
        self.set_prompt_context(context)

        try:
            submission = await self.submissions.read_submission()
        except TuiInputClosed:
            application_error = self._application_lifecycle.exception()
            if application_error is not None:
                if isinstance(application_error, KeyboardInterrupt):
                    raise TuiInterruptRequested from application_error
                raise application_error
            raise EOFError

        if isinstance(submission, TranscriptBacktrackRequest):
            raise TuiTranscriptBacktrackRequested(submission)

        if isinstance(submission, MailboxRunRequest):
            raise TuiMailboxRunRequested(submission)

        if isinstance(submission, TuiSubmission):
            self._consumed_submission = submission
            value = submission.value
            visible = submission.visible_text.strip() or value
        else:
            self._consumed_submission = None
            value = str(submission)
            visible = value

        already_presented = bool(
            isinstance(submission, TuiSubmission)
            and self._interrupt_query is not None
            and self._interrupt_query.stable_id == submission.client_message_id
        )
        if already_presented:
            self._interrupt_query = None

        literal_bang_paste = self._is_literal_bang_paste(submission, value)
        model_submission = self._is_model_submission(
            value,
            literal_bang_paste=literal_bang_paste,
        )
        if model_submission:
            self.set_turn_start_pending(True)
        elif already_presented:
            self._cancel_submission_wait()

        try:
            await self.detach_inline_process()
        except BaseException:
            if model_submission:
                self.set_turn_start_pending(False)
            raise

        self.viewport.reset_view()

        if (
            visible
            and not already_presented
            and not (
            submission_replaces_query(value)
            and not literal_bang_paste
        )
            and not slash_command_notice_message(value)
        ):
            display_text = (
                value.strip()
                if isinstance(submission, TuiSubmission)
                   and not submission.shell_mode
                else visible
            )
            transcript = query_block(display_text, command_aware=False)
            renderer = partial(query_display_block, display_text)
            width = self.terminal_width
            self.document.stage_submission(
                renderer(width),
                transcript_block=transcript,
                raw_text=display_text,
                display_renderer=renderer,
                display_render_width=width,
            )
            if resolve_tui_command(value) is not None:
                self.invalidate()
            else:
                committed = self.document.commit_submission()
                if committed is not None:
                    self.screen.synchronize_next_render()
                    self.screen.transcript_overlay.content_changed()
                    self.viewport.content_appended()

        self.submissions.clear_surface_submission_pending()

        return value

    async def open(self) -> None:
        """启动持久 inline 输入应用并等待首帧完成。"""
        if self.active:
            return None

        if self.input_model.workspace_root is None:
            self.input_model.set_workspace_root(Path.cwd())

        self._closing = False
        self.terminal_progress.clear()

        self._application_lifecycle.reset_for_open()

        self.screen.set_transcript_only(False)

        application = self.screen.application

        previous_render_count = application.render_counter

        application_task = self._application_lifecycle.start()

        while (
            (
                not application.is_running
                or application.render_counter == previous_render_count
            )
            and not application_task.done()
        ):
            await asyncio.sleep(0)

        application_error = self._application_lifecycle.exception()
        if application_error is not None:
            raise application_error

        if not (
            self.screen.directory_trust.active
            or self.screen.startup_gate_active
        ):
            await self._play_startup_animation()

        self.viewport.refresh_geometry()

        for callback in tuple(self._open_callbacks):
            callback()

    async def close(self) -> None:
        """停止输入应用和全部动态任务。"""
        self._closing = True
        self._interrupt_notice = None
        if self._unsubscribe_context_usage is not None:
            self._unsubscribe_context_usage()
            self._unsubscribe_context_usage = None
        self._context_usage_feed = None
        self._application_lifecycle.mark_closing()

        async with self._approval_session_lock:
            await self.screen.approval.close()
            await self._finish_approval_session()

        await self.input_model.close_file_search()

        self._menu_actions.clear()

        self._menu_action_scheduled = False
        self._turn_progress_active = False

        preserve_transcript = self.document.has_conversation

        self._startup_presentations.clear()

        await self._resume_picker.close()
        await self.submissions.close()
        await self.activity.clear()

        self.task_state.clear()
        self._pending_input_turn = None
        self._running_process_status_label = ""
        self._running_user_shell_status_label = ""
        self._running_background_shell_status_label = ""
        self._process_completions.clear()
        self._suppressed_process_completions.clear()
        self.screen.process_status.clear()
        self.screen.user_shell_status.clear()
        self.screen.background_shell_status.clear()

        await self.screen.menu.close()
        # Future.set_result 会在当前事件循环的下一次调度中恢复等待方。
        # 关闭协议返回前让这些调用方完成 finally，避免留下悬挂的菜单协程。
        await asyncio.sleep(0)
        inline_session_id = self._inline_process_session_id
        self.resolve_inline_process("detach", session_id=inline_session_id)
        await self.wait_inline_process_settled(session_id=inline_session_id)
        if self.document.active_kind == "operation":
            self.document.clear_active()

        self.document.discard_submission()
        self.screen.bottom_pane.clear()

        if self.screen.transcript_overlay.active:
            self.screen.set_transcript_overlay(False)
        if self.screen.mailbox_overlay.active:
            self._mailbox_overlay.close()
        if self.screen.static_pager.active:
            self._static_pager.close()

        self.screen.set_transcript_only(preserve_transcript)

        await self._background_tasks.close()

        await self.viewport.close()
        try:
            await self._exit_application(erase=not preserve_transcript)
        finally:
            # Application 退出会写终端收尾序列，标题清理必须拥有最后写入权。
            try:
                self.terminal_progress.close()
                self.screen.directory_trust.close()
                self.screen.set_startup_gate(False)
                self._directory_trust_preserved_startup_gate = False
            finally:
                self._terminal_stderr_guard.close()

    async def view_resume_picker(
        self,
        request: ResumePickerRequest,
    ) -> ResumePickerResult:
        """打开全屏 Resume picker 并返回选择或取消。"""
        return await self._resume_picker.view(request)

    async def view_mailbox_entry(
        self,
        entry_key: str,
        *,
        allow_menu: bool = False
    ) -> bool:
        """冻结原生滚屏并等待单条消息详情关闭。"""
        return await self._mailbox_overlay.view_entry(
            entry_key,
            allow_menu=allow_menu,
        )

    async def finish_startup_gate(self) -> None:
        """释放启动阶段独占画布并恢复主输入焦点。"""
        if not self.screen.startup_gate_active:
            return None
        if self.screen.menu.active:
            await self.screen.menu.close()
        self.screen.set_startup_gate(False)
        self.screen.clear_for_viewport_change()
        await self._play_startup_animation()
        self.viewport.refresh_geometry()

    async def settle_startup_gate(self) -> None:
        """直接提交启动最终帧并释放独占画布。"""
        if not self.screen.startup_gate_active:
            return None
        if self.screen.menu.active:
            await self.screen.menu.close()
        self._settle_startup_presentation()
        self.screen.set_startup_gate(False)
        self.screen.clear_for_viewport_change()

    async def finish_directory_trust(self) -> None:
        """关闭目录信任界面并保留或释放启动输入屏障。"""
        self.screen.directory_trust.close()
        if self._directory_trust_preserved_startup_gate:
            self._directory_trust_preserved_startup_gate = False
            self.viewport.refresh_geometry()
            return None
        await self.finish_startup_gate()

    async def detach_inline_process(self) -> None:
        """在提交新输入前把当前手动 Shell 切换到后台。"""
        if self._inline_process_future is not None:
            inline_session_id = self._inline_process_session_id
            self.resolve_inline_process(
                "detach",
                session_id=inline_session_id,
            )
            await self.wait_inline_process_settled(
                session_id=inline_session_id,
            )
            return None

    async def wait_directory_trust(self) -> bool:
        """等待目录信任界面的下一次选择。"""
        return await self.screen.directory_trust.wait() == "trust"

    async def wait_for_process_routing_boundary(self) -> None:
        """等待当前命令和临时交互结束后再决定进程结果落点。"""
        while (
            self.command_layout_pending
            or self.screen.bottom_pane.transient_active
        ):
            self._process_routing_settled.clear()
            await self._process_routing_settled.wait()

    async def wait_for_application_failure(self) -> BaseException:
        """等待输入应用异常停止并返回原始错误。"""
        return await self._application_lifecycle.wait_failure()

    async def begin_directory_trust(
        self,
        cwd: Path,
        trust_target: Path
    ) -> None:
        """在主 Application 中打开启动阶段的目录信任界面。"""
        self._directory_trust_preserved_startup_gate = (
            self.screen.startup_gate_active
        )
        self.begin_startup_gate()
        self.screen.directory_trust.begin(cwd, trust_target)
        try:
            await self.open()
        except BaseException:
            self.screen.directory_trust.close()
            self._directory_trust_preserved_startup_gate = False
            raise

    async def select_menu(
        self,
        request: MenuRequest
    ) -> typing.Any:
        """在主 Application 画布内读取菜单选择。"""
        self.discard_pending_submission()
        if not self.screen.menu.active:
            await self.viewport.settle_scrollback()
        self._process_routing_settled.clear()
        try:
            return await self.screen.menu.request(request)
        finally:
            self._process_routing_settled.set()
            self.viewport.schedule_scrollback_flush()
            if not self.screen.menu.active:
                self._flush_background_blocks()

    async def present_approval(
        self,
        request: ApprovalRequest
    ) -> ApprovalDecisionValue:
        """展示协调器指定的单条审批并等待用户决策。"""
        owns_session = False
        if self._closing:
            return "decline"
        if not self._approval_session_active:
            await self.begin_approval_session()
            owns_session = True
        try:
            return await self.screen.approval.request(request.presentation)
        finally:
            if owns_session:
                await self.end_approval_session()

    async def _question_timed_out(self, state: MenuState) -> bool:
        """非阻塞提问先静默等待，再逐秒倒计时，用户操作或视图被遮挡后停止自动提交。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _QUESTION_GRACE_SEC + _QUESTION_COUNTDOWN_SEC
        while not state.future.done():
            page = state.request.page
            if page is None or page.interacted or page.confirmation:
                return False
            if (
                self._closing or self._modal_depth or self.screen.menu.state is not state
                or not self.screen.bottom_pane.is_active("menu")
                or not self.screen.application.layout.has_focus(self.screen.menu_control)
            ):
                if page.countdown:
                    state.request = replace(state.request, page=replace(page, countdown=""))
                return False
            remaining = deadline - loop.time()
            if remaining <= 0:
                return True
            if remaining > _QUESTION_COUNTDOWN_SEC:
                delay = remaining - _QUESTION_COUNTDOWN_SEC
            else:
                seconds = math.ceil(remaining)
                duration = f"{seconds // 60}m {seconds % 60:02}s" if seconds >= 60 else f"{seconds}s"
                # 只刷新标题，不重新装配菜单，以保留选项、滚动位置和输入光标。
                state.request = replace(state.request, page=replace(page, countdown=f"auto-resolves in {duration}"))
                self.invalidate()
                delay = remaining - (seconds - 1)
            await asyncio.wait((state.future,), timeout=delay)
        return False

    def _show_question_history(self, request: ElicitationRequest, response: ElicitationResponse) -> None:
        """连接写回成功后在当前终端追加一份可随宽度重排的问答记录。"""
        if self._closing or self.turn_output_suppressed:
            return
        render = partial(question_history, request, response)
        # 正文布局有最小宽度，极窄屏的首次回显仍需按提问卡的物理宽度折行。
        self.append_history_block(
            render(self.screen.menu.get_width()), kind="operation", transcript_block=render(None),
            display_renderer=render, display_render_width=self.terminal_width,
        )

    async def present_elicitation(self, request: ElicitationRequest) -> ElicitationResponse:
        """借用同一审批批次的活动暂停及菜单表面，只清理当前交互创建的视图。"""
        if self._closing:
            return ElicitationResponse("cancel")
        view_id = "mcp-elicitation"

        async def select(menu: MenuRequest) -> str | None:
            """串行队列复用固定视图标识和显示代数，避免保留每次请求的菜单身份。"""
            future = self.screen.menu.push(replace(menu, view_id=view_id))
            self.screen.bottom_pane.activate("menu")
            try:
                state = self.screen.menu.state
                if (
                    request.origin == "user_input" and not request.is_blocking
                    and state is not None and state.future is future and await self._question_timed_out(state)
                ):
                    return QuestionAction.TIMEOUT
                value = await future
                if value is None or isinstance(value, str):
                    return value
                raise ValueError("Invalid elicitation menu value")
            finally:
                self.screen.menu.dismiss_view_by_id(view_id)
                if self._approval_session_active:
                    self.screen.bottom_pane.activate("approval")

        try:
            response = await present_elicitation(request, select)
            if request.origin == "user_input" and response.action != "cancel":
                return replace(response, on_sent=partial(self._show_question_history, request, response))
            return response
        except QuestionInterrupted:
            if request.origin == "user_input" and not self._closing:
                self.submissions.interrupt_turn()
            return ElicitationResponse("cancel")
        finally:
            self.screen.menu.dismiss_view_by_id(view_id)

    async def begin_approval_session(self) -> None:
        """暂停运行活动并激活连续审批表面。"""
        async with self._approval_session_lock:
            if self._closing or self._approval_session_active:
                return None
            self._approval_session_active = True
            try:
                with self.screen.visual_update():
                    if self._approval_activity_sink is not None:
                        await self._approval_activity_sink(True)
                    self.screen.approval.begin_session()
                self.terminal_progress.warning()
            except BaseException:
                await self.screen.approval.end_session()
                await self._finish_approval_session()
                raise

    async def end_approval_session(self) -> None:
        """关闭连续审批表面并恢复整批 activity。"""
        async with self._approval_session_lock:
            with self.screen.visual_update():
                try:
                    await self.screen.approval.end_session()
                finally:
                    await self._finish_approval_session()

    async def bind_approval_activity(
        self,
        sink: typing.Callable[[bool], typing.Awaitable[None]],
    ) -> None:
        """为前台输出会话绑定审批批次事实出口，并同步现有占用。"""
        if self._approval_activity_sink is not None:
            raise RuntimeError("approval activity is already bound")
        if self._approval_session_active:
            await sink(True)
        self._approval_activity_sink = sink

    def unbind_approval_activity(
        self,
        sink: typing.Callable[[bool], typing.Awaitable[None]],
    ) -> None:
        """只解除当前输出会话持有的出口，避免旧会话清理影响新表面。"""
        if self._approval_activity_sink == sink:
            self._approval_activity_sink = None

    async def begin_wait_status(self) -> None:
        """启动覆盖当前交互周期的等待动画。"""
        if self.task_state.turn_wait_active:
            await self.activity.ensure_wait()
            return None
        await self.activity.begin_wait()

    async def begin_upload_status(
        self,
        snapshot: typing.Callable[[], dict[str, typing.Any]]
    ) -> None:
        """启动附件上传动画。"""
        await self.activity.begin_upload(snapshot)

    async def begin_download_status(
        self,
        snapshot: typing.Callable[[], dict[str, typing.Any]]
    ) -> None:
        """启动运行时下载动画。"""
        await self.activity.begin_download(snapshot)

    async def begin_inbuild_status(
        self,
        snapshot: typing.Callable[[], dict[str, typing.Any]]
    ) -> None:
        """启动内置运行时状态动画。"""
        await self.activity.begin_inbuild(snapshot)

    async def begin_external_mcp_status(
        self,
        snapshot: typing.Callable[[], dict[str, typing.Any]]
    ) -> None:
        """启动外部 MCP 状态动画。"""
        await self.activity.begin_external_mcp(snapshot)

    async def begin_compact_status(
        self,
        snapshot: CompactionActivitySource,
    ) -> None:
        """启动对话压缩状态动画。"""
        await self.activity.begin_compact(snapshot)

    async def begin_operation_status(
        self,
        snapshot: typing.Callable[[], dict[str, typing.Any]]
    ) -> None:
        """启动通用前台操作动画。"""
        await self.activity.begin_operation(snapshot)

    async def hold_activity_status(
        self,
        kind: ActivityStatusKind
    ) -> None:
        """保持指定活动的最终状态直至后续替换或清除。"""
        await self.activity.hold(kind)

    async def end_activity_status(
        self,
        kind: ActivityStatusKind | None = None,
        *,
        settle: bool = True
    ) -> None:
        """结束运行期活动动画。"""
        if kind == "wait" and self.submission_wait_pending:
            return None
        await self.activity.stop(kind, settle=settle)

    async def freeze_activity_status(
        self,
        kind: ActivityStatusKind,
    ) -> None:
        """冻结活动状态并等待后续可见结果接管。"""
        lease = self.activity.lease(kind)
        if lease is not None:
            self.activity.freeze(lease)

    async def run_modal(
        self,
        operation: typing.Callable[[], typing.Awaitable[ModalResult]]
    ) -> ModalResult:
        """暂时让出真实终端，并在外部交互结束后刷新几何状态。"""
        self._modal_depth += 1
        self.viewport.pause_scrollback()
        try:
            async with in_terminal(render_cli_done=False):
                return await operation()
        finally:
            self._modal_depth = max(0, self._modal_depth - 1)
            self.viewport.refresh_geometry()


def require_tui_runtime(runtime: ActivityRuntimePort) -> TuiRuntime:
    """验证前端运行期为 TUI 具体实现。"""
    if not isinstance(runtime, TuiRuntime):
        raise TypeError("TUI frontend requires TuiRuntime")
    return runtime


if __name__ == '__main__':
    pass
