# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from dataclasses import replace

from agent.ports import (
    ApprovalReviewCompleted,
    ApprovalReviewStarted,
    AssistantBuffered,
    AssistantSettled,
    AssistantTextPhase,
    ContextCompactionChanged,
    ModelWaitReason,
    ModelWaitRequested,
    OutputActivityPort,
    OutputSurfaceContext,
    PresentationSuperseded,
    ResponseIdentity,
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
        self._retry: RetryChanged | None = None
        self._terminal_status: TurnTerminalStatus | None = None

    async def request_model_wait(self, reason: ModelWaitReason, *, summary_title: str = "") -> None:
        """以当前输出会话内单调 revision 登记模型等待。"""
        self._model_wait_revision += 1
        await self.activity.emit(ModelWaitRequested(
            **self._scope(),
            revision=self._model_wait_revision,
            reason=reason,
            summary_title=summary_title,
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

    async def provider_retry_started(
        self,
        *,
        presentation_epoch: int,
        round_no: int,
        attempt: int,
    ) -> None:
        """原子替换当前模型重试提示，避免连续重试时短暂显示等待状态。"""
        started = RetryChanged(
            **self._scope(), state="started", presentation_epoch=presentation_epoch,
            round=round_no, attempt=attempt,
        )
        if self._retry == started:
            return
        events = (replace(self._retry, state="completed"), started) if self._retry else (started,)
        await self.activity.emit_batch(events)
        self._retry = started

    async def provider_retry_completed(self) -> None:
        """模型恢复输出时结束当前重试提示。"""
        if self._retry is not None:
            await self.activity.emit(replace(self._retry, state="completed"))
            self._retry = None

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
        self._retry = None
        self._terminal_status = status

    @property
    def terminal_status(self) -> TurnTerminalStatus | None:
        """返回已投影的 Turn 终态。"""
        return self._terminal_status

    def _scope(self) -> dict[str, str]:
        """返回当前输出会话的事件 scope。"""
        return {
            "surface_id": self.context.surface_id,
            "turn_id": self.context.turn_id,
        }


if __name__ == '__main__':
    pass
