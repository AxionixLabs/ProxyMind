# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import enum
import typing
from dataclasses import replace

from agent.application.turns.context import TurnContext
from agent.ports.conversation import LocalSessionsPort
from agent.protocol import (
    ModelStreamEndReason,
    SteerTurnInput,
)
from observability import observe_exception
from protocol.schema.stream_events import (
    SessionTitleUpdatedEvent,
    StreamEvent,
    TurnCompletedEvent,
    TurnInputAcceptedEvent,
    TurnInputDiscardedEvent,
)
from protocol.schema.turn_inputs import TurnInput
from ..core.queued import TuiSubmission
from ..runtime.ports import TurnInputRuntimePort
from .title import project_session_title_update

if typing.TYPE_CHECKING:
    from ..application import TuiApplicationHost
    from .state import TuiSessionState


class TurnInputPhase(enum.Enum):
    """描述单个 TUI 控制器当前绑定的本地 Turn 生命周期。"""

    WAITING_START = "waiting_start"
    ACTIVE = "active"
    INTERRUPT_PENDING = "interrupt_pending"
    INTERRUPTING = "interrupting"
    SETTLED = "settled"
    INTERRUPTED_SETTLED = "interrupted_settled"
    DETACHED = "detached"
    CLOSED = "closed"


class _TurnInputLifecycle(object):
    """集中裁决本地 Turn 输入和中断任务可以运行的阶段。"""

    def __init__(self) -> None:
        self.phase = TurnInputPhase.WAITING_START

    @property
    def interrupt_requested(self) -> bool:
        """返回用户中断意图是否仍约束当前控制器。"""
        return self.phase in {
            TurnInputPhase.INTERRUPT_PENDING,
            TurnInputPhase.INTERRUPTING,
            TurnInputPhase.INTERRUPTED_SETTLED,
            TurnInputPhase.DETACHED,
        }

    @property
    def accepts_steer(self) -> bool:
        """返回新输入是否还能归属当前本地 Turn。"""
        return self.phase in {
            TurnInputPhase.WAITING_START,
            TurnInputPhase.ACTIVE,
        }

    @property
    def can_send_steer(self) -> bool:
        """返回后台任务是否可以发送下一条 steer。"""
        return self.phase is TurnInputPhase.ACTIVE

    def activate(self) -> None:
        """进入下一次本地 Turn 启动等待并保留中断意图。"""
        if self.phase is TurnInputPhase.CLOSED:
            raise RuntimeError("cannot activate a closed turn input lifecycle")
        if self.phase is TurnInputPhase.DETACHED:
            raise RuntimeError("cannot activate a detached turn input lifecycle")
        self.phase = (
            TurnInputPhase.INTERRUPT_PENDING
            if self.interrupt_requested
            else TurnInputPhase.WAITING_START
        )

    def mark_started(self) -> bool:
        """登记匹配的本地启动事件并返回是否接受该事件。"""
        if self.phase in {
            TurnInputPhase.SETTLED,
            TurnInputPhase.INTERRUPTED_SETTLED,
            TurnInputPhase.DETACHED,
            TurnInputPhase.CLOSED,
        }:
            return False
        if self.phase is TurnInputPhase.INTERRUPT_PENDING:
            self.phase = TurnInputPhase.INTERRUPTING
        elif self.phase is TurnInputPhase.WAITING_START:
            self.phase = TurnInputPhase.ACTIVE
        return True

    def request_interrupt(self) -> bool:
        """当前轮次处于可中断阶段时登记中断意图。"""
        if self.phase in {
            TurnInputPhase.SETTLED,
            TurnInputPhase.INTERRUPTED_SETTLED,
            TurnInputPhase.DETACHED,
            TurnInputPhase.CLOSED,
        }:
            return False
        if self.phase is TurnInputPhase.WAITING_START:
            self.phase = TurnInputPhase.INTERRUPT_PENDING
        elif self.phase is TurnInputPhase.ACTIVE:
            self.phase = TurnInputPhase.INTERRUPTING
        return True

    def settle(self) -> bool:
        """登记权威终态并返回是否首次完成该转换。"""
        if self.phase in {
            TurnInputPhase.SETTLED,
            TurnInputPhase.INTERRUPTED_SETTLED,
            TurnInputPhase.DETACHED,
            TurnInputPhase.CLOSED,
        }:
            return False
        self.phase = (
            TurnInputPhase.INTERRUPTED_SETTLED
            if self.interrupt_requested
            else TurnInputPhase.SETTLED
        )
        return True

    def detach(self) -> bool:
        """停止本地观察，但不改变本地 Turn 的权威状态。"""
        if self.phase in {TurnInputPhase.DETACHED, TurnInputPhase.CLOSED}:
            return False
        self.phase = TurnInputPhase.DETACHED
        return True

    def close(self) -> None:
        """关闭控制器并禁止后续生命周期转换。"""
        self.phase = TurnInputPhase.CLOSED


class TuiTurnInputControl(object):
    """协调活动轮次的即时输入、下一轮输入和本地中断。"""

    def __init__(
        self,
        controller: "TuiApplicationHost",
        runtime: TurnInputRuntimePort,
        state: "TuiSessionState",
        *,
        cid: str,
        sid: str,
        turn_id: str,
        protocol_client: LocalSessionsPort,
        allow_steer: bool = True,
    ) -> None:
        """绑定当前会话坐标并初始化输入对账状态。"""
        self._controller = controller
        self._runtime = runtime
        self._state = state
        self._target = (cid, sid, turn_id)

        if not isinstance(protocol_client, LocalSessionsPort):
            raise TypeError("TUI turn input requires local sessions")

        self._sessions = protocol_client
        self._allow_steer = bool(allow_steer)
        self._lifecycle = _TurnInputLifecycle()
        self._steer_ids: list[str] = []
        self._discarded_ids: set[str] = set()
        self._steer_task: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._cancel_local_execution: typing.Callable[[], None] | None = None
        self._local_interrupt_requested = False

    @property
    def local_interrupt_requested(self) -> bool:
        """返回本次中断是否取消了尚未提交或已经终结的本地执行。"""
        return self._local_interrupt_requested

    def bind_local_execution(self, cancel: typing.Callable[[], None] | None) -> None:
        """绑定当前根轮次的本地取消入口，由调用方在执行结束时解绑。"""
        self._cancel_local_execution = cancel
        if cancel is not None and self._lifecycle.interrupt_requested:
            self.request_interrupt()

    @property
    def phase(self) -> TurnInputPhase:
        """返回当前本地 Turn 输入控制阶段。"""
        return self._lifecycle.phase

    def activate(self, context: TurnContext) -> None:
        """更新等待内核启动确认的本地轮次。"""
        if context.turn_id != self._target[2]:
            self._retire_target_workers()
        resolution = self._runtime.advance_pending_steers(
            tuple(self._steer_ids),
            settled=False,
        )
        resolved_ids = set(resolution.resolved_ids)
        self._steer_ids = [
            client_message_id
            for client_message_id in self._steer_ids
            if client_message_id not in resolved_ids
        ]
        self._lifecycle.activate()
        self._target = (context.cid, context.sid, context.turn_id)

        for client_message_id in resolution.resolved_ids:
            self._runtime.resolve_pending_steer(client_message_id)
        for submission in resolution.uncertain:
            self._runtime.retain_uncertain_steer(submission)

    def _retire_target_workers(self) -> None:
        """停止只对上一本地 Turn 有效的控制请求。"""
        if self._steer_task is not None and not self._steer_task.done():
            self._steer_task.cancel()
        self._steer_task = None

    def submit(self, submission: TuiSubmission, queue_only: bool) -> bool:
        """按按键意图接管执行期间提交的输入。"""
        captured = self.capture_payload(submission)
        if (
            not self._allow_steer
            or queue_only
            or not self._lifecycle.accepts_steer
        ):
            self._runtime.defer_submission(captured)
            return True

        if captured.shell_mode:
            self._runtime.defer_submission(captured)
            return True

        self._runtime.track_pending_steer(captured)
        if captured.client_message_id not in self._steer_ids:
            self._steer_ids.append(captured.client_message_id)
        self._start_steer_worker()
        return True

    def handle_event(
        self,
        event: StreamEvent
    ) -> TurnInput | None:
        """按内核确认结果完成即时输入或安排下一轮输入。"""
        active_turn_id = self._target[2]
        if event.turn_id != active_turn_id:
            return None

        if isinstance(event, SessionTitleUpdatedEvent):
            if (event.cid, event.sid) != self._target[:2]:
                return None
            project_session_title_update(self._controller, event)
            return None

        if event.type == "turn.started":
            if not self._lifecycle.mark_started():
                return None
            self._runtime.confirm_submitted_input(active_turn_id)
            if self._lifecycle.interrupt_requested:
                self.request_interrupt()
                return None
            if self._allow_steer:
                self._start_steer_worker()
            return None

        if isinstance(event, TurnInputDiscardedEvent):
            if event.client_message_id in self._steer_ids:
                self._discarded_ids.add(event.client_message_id)
            return None

        if isinstance(event, TurnInputAcceptedEvent):
            deferred = self._runtime.discard_rejected_steer(
                event.client_message_id
            )

            pending = (
                self._runtime.resolve_pending_steer(event.client_message_id)
                or deferred
            )

            if pending is None:
                return None

            turn_input = self._input_from_submission(pending)

            self._runtime.append_turn_input(active_turn_id, pending)
            self._start_steer_worker()
            return turn_input

        if not isinstance(event, TurnCompletedEvent):
            return None

        self._lifecycle.settle()
        return None

    def handle_stream_end(self, reason: ModelStreamEndReason) -> None:
        """记录当前本地事件传输的最终结束原因。"""
        if reason not in {
            "settled",
            "fatal",
            "cancelled",
            "protocol_error",
        }:
            raise ValueError(f"invalid turn stream end reason: {reason}")
        if reason == "settled":
            self._lifecycle.settle()

    def request_interrupt(self) -> bool:
        """中止正在提交的输入并且只取消一次本地执行任务。"""
        if self.phase in {TurnInputPhase.CLOSED, TurnInputPhase.DETACHED}:
            return False
        self._lifecycle.request_interrupt()
        self._retire_target_workers()
        if self._cancel_local_execution is None:
            return False
        if not self._local_interrupt_requested:
            self._local_interrupt_requested = True
            self._cancel_local_execution()
        return True

    def abandon(self) -> None:
        """在用户强制退出时停止等待本地控制与输入对账。"""
        if not self._lifecycle.detach():
            return None
        for task in tuple(self._tasks):
            if not task.done():
                task.cancel()

    def restore_draft(self, submission: TuiSubmission) -> None:
        """把取回消息的结构化载荷合并到当前草稿。"""
        if not submission.payload_bound:
            return None
        current_attachments = tuple(
            self._controller.attach.pending_attachments_snapshot()
        )
        self._controller.attach.replace_pending_attachments(
            submission.attachments + current_attachments
        )
        current_extras = self._state.consume_pending_prompt_extras()
        restored_extras = dict(submission.extras)
        restored_extras.update(current_extras)
        self._state.replace_pending_prompt_extras(restored_extras)

    async def close(self) -> None:
        """停止控制请求并对账未确认的活动轮次输入。"""
        tasks = tuple(self._tasks)
        self._tasks.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        self._steer_task = None

        # 轮次完成不能证明未收到回执的即时输入没有执行。
        resolution = self._runtime.close_pending_steers(
            tuple(self._steer_ids), settled=False, retry_ids=tuple(self._discarded_ids),
        )
        self._steer_ids.clear()
        self._discarded_ids.clear()

        retry_client_message_ids = {
            submission.client_message_id
            for submission in resolution.retry
        }
        for client_message_id in resolution.resolved_ids:
            if client_message_id in retry_client_message_ids:
                continue
            self._runtime.resolve_pending_steer(client_message_id)
        for submission in resolution.retry:
            self._runtime.defer_rejected_steer(submission)
        for submission in resolution.uncertain:
            self._runtime.retain_uncertain_steer(submission)
        self._lifecycle.close()

    def capture_payload(self, submission: TuiSubmission) -> TuiSubmission:
        """固定提交时有效的附件与扩展输入。"""
        if submission.payload_bound:
            return submission
        attachments: tuple[dict[str, typing.Any], ...] = ()
        if self._controller.attach.has_pending_attachments():
            attachments = tuple(
                self._controller.attach.consume_pending_attachments()
            )

        extras = self._state.consume_pending_prompt_extras()

        return replace(
            submission,
            attachments=attachments,
            extras=extras,
            payload_bound=True,
        )

    def _start(
        self,
        awaitable: typing.Coroutine[typing.Any, typing.Any, None]
    ) -> asyncio.Task[None]:
        """启动轮次控制请求并跟踪其生命周期。"""
        task = asyncio.create_task(awaitable, name="tui turn input control")
        self._tasks.add(task)
        return task

    def _start_steer_worker(self) -> None:
        """在内核轮次就绪后按提交顺序发送即时输入。"""
        cid, sid, turn_id = self._target
        if (
            not cid
            or not sid
            or not turn_id
            or not self._lifecycle.can_send_steer
            or self._runtime.next_local_steer(tuple(self._steer_ids)) is None
        ):
            return None
        if self._steer_task is not None and not self._steer_task.done():
            return None
        self._steer_task = self._start(
            self._send_pending_steers(cid, sid, turn_id)
        )

    async def _send_pending_steers(
        self,
        cid: str,
        sid: str,
        turn_id: str,
    ) -> None:
        """依次发送当前采样阶段已经暂存的即时输入。"""
        while self._lifecycle.can_send_steer and self._target[2] == turn_id:
            submission = self._runtime.next_local_steer(
                tuple(self._steer_ids),
            )
            if submission is None:
                return None

            self._runtime.mark_pending_steer_sent(
                submission.client_message_id,
            )

            confirmed = await self._send_steer(
                cid,
                sid,
                turn_id,
                submission,
            )

            if not confirmed:
                return None

    async def _send_steer(
        self,
        cid: str,
        sid: str,
        turn_id: str,
        submission: TuiSubmission
    ) -> bool:
        """提交即时输入，并返回内核是否已经明确响应归属。"""
        turn_input = self._input_from_submission(submission)
        wire_input = SteerTurnInput(
            client_message_id=turn_input.client_message_id,
            text=turn_input.text,
            attachments=tuple(turn_input.attachments),
            extras=turn_input.extras,
        )
        try:
            accepted = await self._sessions.steer(cid, sid, turn_id, wire_input)
        except (OSError, TimeoutError, ValueError) as error:
            observe_exception("turn.steer.failed", error, level="WARNING")
            return False
        if accepted is None:
            return not self._runtime.pending_steer_sent_ids((turn_input.client_message_id,))
        if accepted:
            # 排队回执先于模型实际消费，保留输入直到收到回显或终态核验结果。
            return True
        pending = self._runtime.resolve_pending_steer(turn_input.client_message_id)
        if pending is not None:
            self._runtime.defer_rejected_steer(pending)
        return True

    @staticmethod
    def _input_from_submission(submission: TuiSubmission) -> TurnInput:
        """把本地提交转换为本地轮次输入。"""
        return TurnInput(
            client_message_id=submission.client_message_id,
            text=submission.value,
            attachments=submission.attachments,
            extras=submission.extras,
        )


if __name__ == '__main__':
    pass
