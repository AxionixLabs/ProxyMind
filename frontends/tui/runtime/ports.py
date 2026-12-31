# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import typing

from agent.ports.frontend import ActivityStatusKind
from agent.application.views.contracts import PresentationView
from frontends.interaction import PromptContext
from frontends.terminal.capabilities import TerminalCapabilities
from frontends.tui.contracts.menu import MenuRequest
from frontends.tui.contracts.pager import StaticPagerRequest
from frontends.tui.contracts.resume import (
    ResumePickerRequest,
    ResumePickerResult
)
from frontends.tui.contracts.text import FragmentBlock
from agent.application.config.skills import SkillSpec
from ..core.document import (
    TuiBlockKind,
    WidthBlockRenderer,
)
from ..core.interrupt import InterruptDisposition
from ..core.queued import (
    SteerResolution,
    TuiSubmission,
)


class MenuSelectionPort(typing.Protocol):
    """描述只读菜单 feature 所需的菜单选择能力。"""

    async def select_menu(self, request: MenuRequest) -> typing.Any:
        """打开菜单并返回用户选择。"""
        ...


class ResumePickerPort(typing.Protocol):
    """描述 history feature 所需的全屏 Resume 选择能力。"""

    async def view_resume_picker(
        self,
        request: ResumePickerRequest,
    ) -> ResumePickerResult:
        """打开 Resume picker 并返回选择或取消。"""
        ...


class StaticPagerRuntimePort(typing.Protocol):
    """描述 feature 打开只读全屏静态页面所需的能力。"""

    def open_static_pager(
        self,
        request: StaticPagerRequest,
        *,
        allow_approval: bool = False,
    ) -> bool:
        """打开静态页面并返回是否成功切换画面。"""
        ...


class SkillInputModelPort(typing.Protocol):
    """描述 skills feature 读取的输入模型能力。"""

    @property
    def skills(self) -> tuple[SkillSpec, ...]:
        """返回当前已配置的 skill 快照。"""
        ...

    def set_skills(self, skills: typing.Iterable[SkillSpec]) -> None:
        """刷新输入补全使用的 skill 快照。"""
        ...


class SkillRuntimePort(MenuSelectionPort, typing.Protocol):
    """描述 skills feature 所需的菜单和输入能力。"""

    @property
    def input_model(self) -> SkillInputModelPort:
        """返回用于读取 skill 快照的输入模型。"""
        ...

    def replace_input_text(
        self,
        text: str,
        *,
        selected_skill: bool = False,
    ) -> None:
        """替换主输入内容并记录 skill 选择。"""
        ...

    def open_skill_search(self) -> None:
        """在主输入框中放入 `@` 并打开原生 skill 补全。"""
        ...

    def update_menu(self, request: MenuRequest) -> None:
        """刷新当前 skill 管理菜单的选项状态。"""
        ...


class TurnRuntimePort(typing.Protocol):
    """描述单轮模型执行所需的最小运行时能力。"""

    @property
    def submit_pending_steers_after_interrupt(self) -> bool:
        """返回当前中断是否应在终态后提交已采样的即时输入。"""
        ...

    @property
    def uncertain_steers_active(self) -> bool:
        """返回当前是否存在归属未确认的输入。"""
        ...

    def set_execution_active(self, active: bool) -> None:
        """更新模型轮次执行状态。"""
        ...

    def clear_active_renderable(self) -> None:
        """清除已经停止的流式展示尾部。"""
        ...

    def begin_interrupt_settlement(self) -> None:
        """登记本地中断反馈，但不结束权威 Turn 展示。"""
        ...

    def prepare_interrupted_presentation(self) -> None:
        """立即停止旧轮动态正文继续上屏，并保留内核终态观察。"""
        ...

    def finish_interrupted_presentation(self) -> None:
        """收束旧轮活动展示，保留已经上屏的待执行问题。"""
        ...

    def set_turn_start_pending(self, pending: bool) -> None:
        """更新已提交但尚未开始的模型轮次状态。"""
        ...

    def bind_interrupt_handler(
        self,
        handler: typing.Callable[[], InterruptDisposition] | None
    ) -> None:
        """绑定或清除当前可中断生命周期的取消函数。"""
        ...

    def bind_stream_command_handler(
        self,
        handler: typing.Callable[[str], bool] | None
    ) -> None:
        """绑定或清除忙碌期间的命令分派函数。"""
        ...

    def bind_turn_input_handler(
        self,
        handler: typing.Callable[[TuiSubmission, bool], bool] | None
    ) -> None:
        """绑定或清除活动模型轮次的输入接管函数。"""
        ...

    def bind_queued_restore_handler(
        self,
        handler: typing.Callable[[TuiSubmission], None] | None
    ) -> None:
        """绑定或清除取回队列消息时的结构化草稿恢复。"""
        ...

    def restore_interrupted_submissions(self) -> bool:
        """按中断按键意图提交即时输入或恢复普通遗留输入。"""
        ...

    def clear_pending_steer_interrupt_intent(self) -> None:
        """清除未形成中断终态的 Esc 即时提交意图。"""
        ...

    async def wait_for_application_failure(self) -> BaseException:
        """等待输入应用异常停止并返回原始错误。"""
        ...

    async def wait_for_exit_request(self) -> None:
        """等待会话的显式退出；实现方不得把它视为内核轮次终态。"""
        ...


class TurnInputRuntimePort(typing.Protocol):
    """描述活动轮次输入对账所需的最小运行时能力。"""

    def confirm_submitted_input(self, turn_id: str) -> None:
        """仅在当前轮次启动后允许其用户输入进入不可撤销的原生滚屏。"""
        ...

    def start_background_task(
        self,
        coroutine: typing.Coroutine[typing.Any, typing.Any, None],
        *,
        name: str
    ) -> asyncio.Task[None]:
        """托管不阻塞当前轮次关闭的内核控制请求。"""
        ...

    def resolve_pending_steer(
        self,
        client_message_id: str,
    ) -> TuiSubmission | None:
        """停止展示一条已经完成归属转换的输入。"""
        ...

    def retain_uncertain_steer(self, submission: TuiSubmission) -> None:
        """保留一条不得自动重试的未确认输入。"""
        ...

    def defer_submission(self, submission: TuiSubmission) -> None:
        """把用户主动排队的输入保留到后续模型轮次。"""
        ...

    def track_pending_steer(self, submission: TuiSubmission) -> None:
        """展示一条等待当前轮次接收的输入。"""
        ...

    def next_local_steer(
        self,
        client_message_ids: tuple[str, ...],
    ) -> TuiSubmission | None:
        """返回指定内核轮次最早一条尚未发送的输入。"""
        ...

    def mark_pending_steer_sent(self, client_message_id: str) -> None:
        """把一条本地 steer 标记为已发送待确认。"""
        ...

    def pending_steer_sent_ids(
        self,
        client_message_ids: tuple[str, ...],
    ) -> tuple[str, ...]:
        """返回指定内核轮次需要对账的已发送输入标识。"""
        ...

    def advance_pending_steers(
        self,
        client_message_ids: tuple[str, ...],
        *,
        settled: bool,
    ) -> SteerResolution:
        """进入 continuation 并裁决上一轮的输入。"""
        ...

    def close_pending_steers(
        self,
        client_message_ids: tuple[str, ...],
        *,
        settled: bool,
        committed_ids: tuple[str, ...] = (),
        retry_ids: tuple[str, ...] = (),
    ) -> SteerResolution:
        """关闭指定内核轮次的输入账本并返回恢复决议。"""
        ...

    def discard_rejected_steer(self, client_message_id: str) -> TuiSubmission | None:
        """移除已经确认消费的即时输入重试项。"""
        ...

    def append_turn_input(
        self,
        turn_id: str,
        submission: TuiSubmission
    ) -> bool:
        """把已确认的即时输入追加到当前轮次正文并返回是否成功。"""
        ...

    def defer_rejected_steer(self, submission: TuiSubmission) -> None:
        """把未消费的即时输入保留到下一轮优先重试。"""
        ...


class ForegroundRuntimePort(typing.Protocol):
    """描述前台任务屏障所需的最小会话运行时能力。"""

    def finish_command_layout(self, *, force: bool = False) -> None:
        """结束当前命令结果交接并请求重绘。"""
        ...

    def start_background_task(
        self,
        coroutine: typing.Coroutine[typing.Any, typing.Any, None],
        *,
        name: str
    ) -> asyncio.Task[None]:
        """启动由 TUI 生命周期管理的前台后台任务。"""
        ...

    def discard_pending_submission(self) -> None:
        """清理由命令分派结束后仍未接管的暂存输入。"""
        ...

    def set_foreground_active(self, active: bool) -> None:
        """更新下一轮开始前的前台屏障状态。"""
        ...

    def bind_stream_command_handler(
        self,
        handler: typing.Callable[[str], bool] | None
    ) -> None:
        """绑定或清除忙碌期间的命令分派函数。"""
        ...

    def bind_interrupt_handler(
        self,
        handler: typing.Callable[[], InterruptDisposition] | None
    ) -> None:
        """绑定或清除当前可中断生命周期的取消函数。"""
        ...

    def activity_handoff(
        self,
        kind: ActivityStatusKind | None
    ) -> contextlib.AbstractContextManager[None]:
        """创建一次活动状态交接上下文。"""
        ...

    def queue_background_block(
        self,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None
    ) -> None:
        """在流式正文边界提交后台状态正文。"""
        ...


class ProcessRuntimePort(typing.Protocol):
    """描述进程 feature 在一个 TUI 会话内可使用的最小运行时能力。"""

    context: PromptContext

    @property
    def execution_active(self) -> bool:
        """判断当前是否仍有前台模型轮次。"""
        ...

    def add_turn_finished_callback(self, callback: typing.Callable[[], None]) -> typing.Callable[[], None]:
        """订阅轮次收束，进程监视器退出时调用返回的解绑函数。"""
        ...

    @property
    def terminal_capabilities(self) -> TerminalCapabilities:
        """返回会话冻结的终端能力。"""
        ...

    @property
    def inline_process_session_id(self) -> str:
        """返回当前嵌入正文的进程会话标识。"""
        ...

    @property
    def inline_process_session_ids(self) -> tuple[str, ...]:
        """返回仍由 UserShell watcher 管理的全部会话标识。"""
        ...

    @property
    def background_process_session_ids(self) -> frozenset[str]:
        """返回已切入后台的 UserShell 会话标识。"""
        ...

    @property
    def terminal_width(self) -> int:
        """返回当前终端的显示宽度。"""
        ...

    def set_process_status_label(self, label: str) -> None:
        """更新进程状态摘要行。"""
        ...

    def set_user_shell_status_label(self, label: str) -> None:
        """更新手动 Shell 后台动画摘要行。"""
        ...

    def set_background_shell_status_label(self, label: str) -> None:
        """更新全部后台 Shell 动画摘要行。"""
        ...

    def process_completion_snapshots(self) -> tuple[dict[str, typing.Any], ...]:
        """返回等待用户确认的进程完成快照。"""
        ...

    def acknowledge_process_completion(self, session_id: typing.Any) -> None:
        """确认并移除一项进程完成快照。"""
        ...

    def suppress_process_completion(self, session_id: str) -> None:
        """抑制用户主动停止会话产生的完成摘要。"""
        ...

    def consume_suppressed_process_completion(self, session_id: str) -> bool:
        """消费一项已抑制的进程完成标识。"""
        ...

    def cancel_background_session_task(self, session_id: str) -> None:
        """取消指定进程会话的后台监视任务。"""
        ...

    def append_block(
        self,
        block: FragmentBlock,
        *,
        kind: TuiBlockKind = "system"
    ) -> None:
        """追加进程 feature 产生的稳定正文。"""
        ...

    def begin_inline_process(
        self,
        session_id: str,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None,
        gap_before: int | None = None
    ) -> asyncio.Future[typing.Any]:
        """在正文中创建可更新的 Shell 执行单元。"""
        ...

    async def handoff_inline_process(self) -> None:
        """提交当前 Shell 并等待其稳定正文进入终端滚屏区。"""
        ...

    async def start_inline_process(
        self,
        session_id: str,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None,
        gap_before: int | None = None
    ) -> asyncio.Future[typing.Any]:
        """按顺序完成前一 Shell 的交接并创建新的正文执行单元。"""
        ...

    def update_inline_process(
        self,
        block: FragmentBlock,
        *,
        session_id: str | None = None,
        transcript_block: FragmentBlock | None = None,
        gap_before: int | None = None
    ) -> None:
        """更新正文中的 Shell 执行单元。"""
        ...

    def resolve_inline_process(
        self,
        value: typing.Any = None,
        *,
        session_id: str | None = None
    ) -> None:
        """提交 Shell 执行单元的动作结果。"""
        ...

    async def wait_inline_process_settled(
        self,
        session_id: str | None = None
    ) -> None:
        """等待正文中的 Shell 执行单元收束。"""
        ...

    def dismiss_inline_process(self, session_id: str | None = None) -> None:
        """清理未提交的 Shell 执行单元。"""
        ...

    def mark_inline_process_background(self, session_id: str) -> None:
        """把已切后台的 UserShell 标记为后台终端。"""
        ...

    def append_history_block(
        self,
        block: FragmentBlock,
        *,
        kind: TuiBlockKind = "operation",
        transcript_block: FragmentBlock | None = None,
        source: PresentationView | None = None,
        raw_text: str | None = None,
        display_renderer: WidthBlockRenderer | None = None,
        display_render_width: int | None = None,
    ) -> None:
        """追加后台命令完成历史，不修改原稳定块。"""
        ...

    def settle_detached_inline_process(
        self,
        session_id: str
    ) -> None:
        """释放已完成后台 Shell 的运行状态。"""
        ...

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
        """把 Shell 执行单元及可选宽度重排入口提交为稳定正文。"""
        ...

    def commit_process_result(
        self,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None
    ) -> None:
        """提交已结束且属于当前会话的进程摘要。"""
        ...

    def start_background_session_task(
        self,
        session_id: str,
        coroutine: typing.Coroutine[typing.Any, typing.Any, None]
    ) -> None:
        """启动指定进程会话的唯一后台监视任务。"""
        ...

    def retain_process_completion(
        self,
        snapshot: dict[str, typing.Any],
        *,
        label: str
    ) -> None:
        """保存不属于当前会话的进程完成快照。"""
        ...

    def queue_background_block(
        self,
        block: FragmentBlock,
        *,
        transcript_block: FragmentBlock | None = None
    ) -> None:
        """在流式边界提交后台进程摘要。"""
        ...

    async def select_menu(self, request: MenuRequest) -> typing.Any:
        """打开进程 feature 所需的菜单并返回用户选择。"""
        ...

    async def wait_for_process_routing_boundary(self) -> None:
        """等待命令结果路由到稳定正文的安全边界。"""
        ...


if __name__ == '__main__':
    pass
