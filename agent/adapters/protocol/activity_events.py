# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from agent.ports import (
    ApprovalReviewCompleted,
    ApprovalReviewStarted,
    AssistantBuffered,
    AssistantSettled,
    AssistantTextPhase,
    ContextCompactionChanged,
    ModelWaitReason,
    ModelWaitRequested,
    OutputActivityEvent,
    OutputActivityPort,
    OutputSurfaceContext,
    PresentationSuperseded,
    RecoveryActivityMode,
    RecoveryChanged,
    ResponseIdentity,
    RetryActivitySource,
    RetryActivityState,
    RetryChanged,
    TerminalWaitCompleted,
    TerminalWaitStarted,
    ToolActivityKind,
    ToolBatchCompleted,
    ToolBatchStarted,
    ToolCompleted,
    ToolStarted,
    TurnTerminal,
    TurnTerminalStatus,
    TransportRecoveryPhase,
)
from protocol.schema.stream_events import ContextCompactionEvent


def normalize_turn_terminal_status(status: str) -> TurnTerminalStatus:
    """把 Harness 运行结果收窄为展示 reducer 的终态分类。"""
    if status == "completed":
        return "completed"
    if status == "interrupted":
        return "interrupted"
    if status == "cancelled":
        return "cancelled"
    if status == "reconciliation_required":
        return "reconciliation_required"
    return "failed"


class TurnActivityProjector:
    """把已校验的 Turn 事实投影为单一输出会话的展示事件。"""

    def __init__(
        self,
        context: OutputSurfaceContext,
        activity: OutputActivityPort,
    ) -> None:
        """绑定不可变的输出 scope 和其活动事件出口。"""
        if not isinstance(context, OutputSurfaceContext):
            raise TypeError("output surface context is required")
        self.context = context
        self.activity = activity
        self._model_wait_revision: int = 0
        self._presentation_epoch: int = 1
        self._round: int = 1
        self._attempt: int = 1
        self._event_seq: int = 0
        self._transport_retry_generation: int = 0
        self._active_retries: dict[
            RetryActivitySource,
            tuple[int, int, int],
        ] = {}
        self._terminal_status: TurnTerminalStatus | None = None

    def observe_presentation(
        self,
        *,
        presentation_epoch: int,
        round_no: int,
        attempt: int,
    ) -> None:
        """更新已通过 Canonical Item 验证的展示 Attempt 身份。"""
        for field_name, value in (
            ("presentation_epoch", presentation_epoch),
            ("round", round_no),
            ("attempt", attempt),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{field_name} must be positive")
        self._presentation_epoch = presentation_epoch
        self._round = round_no
        self._attempt = attempt

    def observe_event_seq(self, event_seq: int | None) -> None:
        """推进当前输出会话已验证的持久事件水位。"""
        if event_seq is None:
            return None
        if isinstance(event_seq, bool) or not isinstance(event_seq, int):
            raise TypeError("event_seq must be an integer")
        if event_seq < self._event_seq:
            return None
        self._event_seq = event_seq

    async def request_model_wait(self, reason: ModelWaitReason) -> None:
        """以当前输出会话内单调 revision 登记模型等待。"""
        self._model_wait_revision += 1
        await self.activity.emit(ModelWaitRequested(
            **self._scope(),
            revision=self._model_wait_revision,
            reason=reason,
        ))

    async def context_compaction(self, event: ContextCompactionEvent) -> None:
        """发布当前自动压缩 Item 的活动事实，不启动本地压缩流程。"""
        if (
            event.cid != self.context.cid or event.sid != self.context.sid
            or event.turn_id != self.context.turn_id
        ):
            raise ValueError("compaction event does not match surface scope")
        if event.trigger != "automatic" or event.phase == "standalone":
            return
        if event.event_seq is None:
            raise ValueError("automatic compaction requires event_seq")
        await self.activity.emit(ContextCompactionChanged(
            **self._scope(),
            item_id=event.item_id,
            status=(
                "started" if event.item_status == "in_progress"
                else "completed" if event.item_status == "completed" else "failed"
            ),
            event_seq=event.event_seq,
            presentation_epoch=event.presentation_epoch,
        ))

    async def assistant_buffered(
        self,
        identity: ResponseIdentity,
        item_id: str,
        *,
        phase: AssistantTextPhase | None = None,
    ) -> None:
        """登记尚未实际可见的 assistant 正文。"""
        await self.activity.emit(AssistantBuffered(
            **self._scope(),
            identity=identity,
            item_id=item_id,
            phase=phase,
        ))

    async def assistant_settled(
        self,
        identity: ResponseIdentity,
        item_id: str,
        *,
        phase: AssistantTextPhase | None = None,
    ) -> None:
        """登记已稳定的 assistant 正文段。"""
        await self.activity.emit(AssistantSettled(
            **self._scope(),
            identity=identity,
            item_id=item_id,
            phase=phase,
        ))

    async def presentation_superseded(
        self,
        *,
        superseded_epoch: int,
        presentation_epoch: int,
    ) -> None:
        """登记 Worker 展示代次的确定替换边界。"""
        await self.activity.emit(PresentationSuperseded(
            **self._scope(),
            superseded_epoch=superseded_epoch,
            presentation_epoch=presentation_epoch,
        ))

    async def tool_batch_started(self, batch_id: str) -> None:
        """登记已开始接收的工具批次。"""
        await self.activity.emit(ToolBatchStarted(
            **self._scope(),
            batch_id=batch_id,
        ))

    async def tool_batch_completed(self, batch_id: str) -> None:
        """登记已完整接收的工具批次。"""
        await self.activity.emit(ToolBatchCompleted(
            **self._scope(),
            batch_id=batch_id,
        ))

    async def tool_started(
        self,
        tool_id: str,
        tool_kind: ToolActivityKind,
        *,
        name: str = "",
    ) -> None:
        """为一个具名工具登记活动 lease。"""
        await self.activity.emit(ToolStarted(
            **self._scope(),
            tool_id=tool_id,
            tool_kind=tool_kind,
            name=name,
        ))

    async def tool_completed(
        self,
        tool_id: str,
        tool_kind: ToolActivityKind,
        *,
        name: str = "",
    ) -> None:
        """释放匹配的具名工具活动 lease。"""
        await self.activity.emit(ToolCompleted(
            **self._scope(),
            tool_id=tool_id,
            tool_kind=tool_kind,
            name=name,
        ))

    async def tool_completed_and_wait(
        self,
        tool_id: str,
        tool_kind: ToolActivityKind,
        *,
        name: str = "",
    ) -> None:
        """原子释放工具活动 lease 并登记后续模型等待。"""
        self._model_wait_revision += 1
        await self.activity.emit_batch((
            ToolCompleted(
                **self._scope(),
                tool_id=tool_id,
                tool_kind=tool_kind,
                name=name,
            ),
            ModelWaitRequested(
                **self._scope(),
                revision=self._model_wait_revision,
                reason="tool_result",
            ),
        ))

    async def terminal_wait_started(
        self,
        call_id: str,
        session_id: str,
        *,
        command: str = "",
    ) -> None:
        """登记一个工具派生的后台终端等待。"""
        await self.activity.emit(TerminalWaitStarted(
            **self._scope(),
            call_id=call_id,
            session_id=session_id,
            command=command,
        ))

    async def terminal_wait_completed(
        self,
        call_id: str,
        session_id: str,
        *,
        command: str = "",
    ) -> None:
        """释放匹配的后台终端等待。"""
        await self.activity.emit(TerminalWaitCompleted(
            **self._scope(),
            call_id=call_id,
            session_id=session_id,
            command=command,
        ))

    async def approval_review_started(
        self,
        review_id: str,
        approval_id: str,
        call_id: str,
        *,
        action_summary: str,
        presentation_epoch: int,
    ) -> None:
        """为一项自动评审登记独立活动 lease。"""
        await self.activity.emit(ApprovalReviewStarted(
            **self._scope(),
            review_id=review_id,
            approval_id=approval_id,
            call_id=call_id,
            action_summary=action_summary,
            presentation_epoch=presentation_epoch,
        ))

    async def approval_review_completed(
        self,
        review_id: str,
        approval_id: str,
        call_id: str,
        *,
        action_summary: str,
        presentation_epoch: int,
    ) -> None:
        """释放一项自动评审的活动 lease。"""
        await self.activity.emit(ApprovalReviewCompleted(
            **self._scope(),
            review_id=review_id,
            approval_id=approval_id,
            call_id=call_id,
            action_summary=action_summary,
            presentation_epoch=presentation_epoch,
        ))

    async def retry_changed(
        self,
        source: RetryActivitySource,
        state: RetryActivityState,
        *,
        presentation_epoch: int,
        round_no: int,
        attempt: int,
    ) -> None:
        """登记一个具名重试来源的状态变化。"""
        await self.activity.emit(RetryChanged(
            **self._scope(),
            source=source,
            state=state,
            presentation_epoch=presentation_epoch,
            round=round_no,
            attempt=attempt,
        ))

    async def provider_retry_started(
        self,
        *,
        presentation_epoch: int,
        round_no: int,
        attempt: int,
    ) -> None:
        """用服务端的模型 Attempt 身份启动 provider retry lease。"""
        self.observe_presentation(
            presentation_epoch=presentation_epoch,
            round_no=round_no,
            attempt=attempt,
        )
        await self._start_retry(
            "provider",
            presentation_epoch=presentation_epoch,
            round_no=round_no,
            attempt=attempt,
        )

    async def provider_retry_completed(self) -> None:
        """释放当前 provider retry lease。"""
        await self._complete_retry("provider")

    async def transport_recovery_changed(
        self,
        phase: TransportRecoveryPhase,
        event_seq: int,
    ) -> None:
        """投影传输重连、静默 replay 和追平边界。"""
        self.observe_event_seq(event_seq)
        if phase == "reconnecting":
            if "transport" in self._active_retries:
                return None
            self._transport_retry_generation += 1
            await self._start_retry(
                "transport",
                presentation_epoch=self._presentation_epoch,
                round_no=self._round,
                attempt=self._transport_retry_generation,
                recovery=RecoveryChanged(
                    **self._scope(), mode="live", event_seq=self._event_seq,
                ),
            )
            return None
        if phase == "replaying":
            await self._complete_retry("transport", recovery=RecoveryChanged(
                **self._scope(), mode="replaying", event_seq=self._event_seq,
            ))
            return None
        if phase == "caught_up":
            await self._complete_retry("transport", recovery=RecoveryChanged(
                **self._scope(), mode="caught_up", event_seq=self._event_seq,
            ))
            return None
        if phase == "closed":
            await self._complete_retry("transport")
            return None
        raise ValueError("transport recovery phase is invalid")

    async def close_retries(self) -> None:
        """幂等释放当前输出会话的全部 retry lease。"""
        events = tuple(
            event
            for source in tuple(self._active_retries)
            if (event := self._retry_completion(source)) is not None
        )
        if events:
            await self.activity.emit_batch(events)
            self._active_retries.clear()

    async def _start_retry(
        self,
        source: RetryActivitySource,
        *,
        presentation_epoch: int,
        round_no: int,
        attempt: int,
        recovery: RecoveryChanged | None = None,
    ) -> None:
        """替换同来源的旧 retry lease 并登记新身份。"""
        identity = (presentation_epoch, round_no, attempt)
        if self._active_retries.get(source) == identity:
            return None
        started = RetryChanged(
            **self._scope(),
            source=source,
            state="started",
            presentation_epoch=presentation_epoch,
            round=round_no,
            attempt=attempt,
        )
        completed = self._retry_completion(source)
        events: list[OutputActivityEvent] = []
        if recovery is not None:
            events.append(recovery)
        if completed is not None:
            events.append(completed)
        events.append(started)
        await self.activity.emit_batch(tuple(events))
        self._active_retries[source] = identity

    def _retry_completion(self, source: RetryActivitySource) -> RetryChanged | None:
        """构造当前 retry 的释放事实，提交成功前保留原身份。"""
        identity = self._active_retries.get(source)
        if identity is None:
            return None
        presentation_epoch, round_no, attempt = identity
        return RetryChanged(
            **self._scope(),
            source=source,
            state="completed",
            presentation_epoch=presentation_epoch,
            round=round_no,
            attempt=attempt,
        )

    async def _complete_retry(
        self,
        source: RetryActivitySource,
        *,
        recovery: RecoveryChanged | None = None,
    ) -> None:
        """原子释放 retry 并提交同一传输边界的恢复状态。"""
        events: list[OutputActivityEvent] = []
        completed = self._retry_completion(source)
        if completed is not None:
            events.append(completed)
        if recovery is not None:
            events.append(recovery)
        if events:
            await self.activity.emit_batch(tuple(events))
            self._active_retries.pop(source, None)

    async def recovery_changed(
        self,
        mode: RecoveryActivityMode,
        *,
        event_seq: int,
    ) -> None:
        """登记当前输出会话的恢复模式和水位。"""
        await self.activity.emit(RecoveryChanged(
            **self._scope(),
            mode=mode,
            event_seq=event_seq,
        ))

    async def turn_terminal(self, status: TurnTerminalStatus) -> None:
        """登记 Turn 的确定终态或对账暂停态。"""
        if self._terminal_status is not None:
            if self._terminal_status != status:
                raise ValueError("turn terminal status conflicts with existing state")
            return None
        await self.activity.emit(TurnTerminal(
            **self._scope(),
            status=status,
        ))
        self._terminal_status = status

    @property
    def terminal_status(self) -> TurnTerminalStatus | None:
        """返回已投影的 Turn 终态。"""
        return self._terminal_status

    @property
    def event_seq(self) -> int:
        """返回当前输出会话已确认的持久事件水位。"""
        return self._event_seq

    def _scope(self) -> dict[str, str]:
        """返回当前输出会话的事件 scope。"""
        return {
            "surface_id": self.context.surface_id,
            "turn_id": self.context.turn_id,
        }


if __name__ == '__main__':
    pass
