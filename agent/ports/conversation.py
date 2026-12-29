# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import (
    Callable,
    Collection,
)
from dataclasses import dataclass
from pathlib import Path

from agent.domain.hooks import SessionEndReason
from agent.domain.transcripts import TranscriptEntry
from agent.ports.workspace import WorkspaceChangePort
from agent.ports.session_deletion import SessionDeletionResult
from agent.protocol import AssistantReplySnapshot
from agent.protocol.context_usage import ContextUsageRecord
from agent.protocol.commands import (
    ConversationForkReceipt,
    SteerTurnInput,
    TurnCoordinates,
)

if typing.TYPE_CHECKING:
    from agent.application.views.context_usage import (
        ContextUsageView,
        SessionExitSnapshot,
    )

__all__ = (
    "ConfirmedTurn",
    "ContextUsageFeed",
    "ConversationHistoryPort",
    "RootConversationPort",
)


@dataclass(frozen=True, slots=True)
class ConfirmedTurn:
    """对账后已写入转录的终态，仅携带本次新补写的答复供活动会话展示。"""

    coordinates: TurnCoordinates
    status: typing.Literal["completed", "failed", "interrupted"]
    recovered_reply: str = ""


@dataclass(frozen=True, slots=True)
class GoalSnapshot:
    """当前线程的目标状态和内核累计用量。"""

    objective: str
    status: str
    tokens: int
    budget: int | None


@dataclass(frozen=True, slots=True)
class TimelineRecord:
    """不含模型上下文和工具原文的内核历史索引。"""

    position: int
    kind: str
    turn_id: str
    status: str = ""


class ThreadTasksPort(typing.Protocol):
    """由本地线程适配器实现，管理操作必须核对当前工作区和会话，不自行提交任务。"""

    async def goal(
        self, cid: str, sid: str, action: typing.Literal["get", "pause", "clear"],
    ) -> GoalSnapshot | None:
        """读取、暂停或清除已保存的目标，启动目标由根轮次负责。"""
        ...

    async def queued(self, cid: str, sid: str) -> tuple[str, ...]:
        """按内核顺序返回排队输入的文本摘要，前端不得再次出队。"""
        ...

    async def timeline(self, cid: str, sid: str, limit: int) -> tuple[TimelineRecord, ...]:
        """返回当前线程最近的历史索引。"""
        ...


@typing.runtime_checkable
class LocalSessionsPort(typing.Protocol):
    """由本地内核适配器按会话身份提供追加输入、终态对账和分支操作。"""

    async def steer(self, cid: str, sid: str, turn_id: str, value: SteerTurnInput) -> bool | None:
        """返回排队成功、明确拒收或未知。写入以输入事件为准，未知时禁止重发。"""
        ...

    async def reconcile_turn(self, coordinates: TurnCoordinates) -> ConfirmedTurn | None:
        """核实并持久化指定轮次终态，无证据时保持待确认且不得重新提交。"""
        ...

    async def fork_session(
        self, *, cid: str, sid: str, request_id: str,
        prompt_source: typing.Literal["none", "server", "client"], before_turn_id: str | None = None,
    ) -> ConversationForkReceipt:
        """复制边界之前的可见消息，并回传可选的原始提示。"""
        ...


@typing.runtime_checkable
class LocalSessionHost(typing.Protocol):
    """由本机组合根提供会话操作，随应用宿主关闭。"""

    @property
    def local_sessions(self) -> LocalSessionsPort:
        """返回当前宿主的本地会话适配器。"""
        ...


class ContextUsageFeed(typing.Protocol):
    """提供根会话用量的只读视图；订阅者须在展示生命周期结束时解除订阅。"""

    @property
    def view(self) -> "ContextUsageView":
        """读取空闲期间仍保留的当前投影。"""
        ...

    def subscribe(
        self, listener: Callable[["ContextUsageView"], None],
    ) -> Callable[[], None]:
        """立即发送当前视图，并返回幂等取消订阅函数。"""
        ...


class ConversationHistoryPort(typing.Protocol):
    """定义入口查询和维护本地会话游标所需的边界。"""

    def load_context_usage(self, cid: str, sid: str) -> ContextUsageRecord | None:
        """读取随历史游标保留的已确认用量缓存，不补算缺失数据。"""
        ...

    def save_context_usage(self, record: ContextUsageRecord) -> bool:
        """单调缓存完整事实，返回是否已持久化。"""
        ...

    @property
    def ttl_ms(self) -> int:
        """返回历史游标的保留时间。"""
        ...

    @property
    def max_items(self) -> int:
        """返回历史游标的容量上限。"""
        ...

    def touch(
        self,
        metadata: dict[str, str],
        *,
        workspace: str,
        title: str = "",
        source: str,
    ) -> None:
        """更新指定会话的本地历史游标。"""
        ...

    def update_title(
        self,
        cid: str,
        sid: str,
        title: str,
    ) -> bool:
        """用服务端权威标题更新已有的本地会话游标。"""
        ...

    def recent(
        self,
        *,
        workspace: str | Path | None = None,
        sources: Collection[str] | None = None,
        status: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, typing.Any]]:
        """返回最近的可恢复会话。"""
        ...

    def find(
        self,
        session_id: str,
        *,
        workspace: str | Path | None = None,
        sources: Collection[str] | None = None,
        status: str | None = None,
    ) -> dict[str, typing.Any] | None:
        """按标识查找可恢复会话。"""
        ...

    def read_transcript(self, session_id: str) -> tuple[TranscriptEntry, ...]:
        """读取指定会话的结构化 Transcript。"""
        ...

    def prepare_fork(
        self,
        cid: str,
        sid: str,
        before_turn_id: str = "",
    ) -> str:
        """返回持久化的分支幂等请求标识。"""
        ...

    def clear_fork(
        self,
        cid: str,
        sid: str,
        request_id: str,
        before_turn_id: str = "",
    ) -> None:
        """清除已经收束的分支幂等请求。"""
        ...

    def unarchive(self, *, cid: str, sid: str) -> dict[str, typing.Any]:
        """把指定会话恢复到 active 集合。"""
        ...

    def archive(self, *, cid: str, sid: str) -> dict[str, typing.Any]:
        """把指定会话迁移到 archived 集合。"""
        ...


class RootConversationPort(typing.Protocol):
    """定义入口观察和控制根会话生命周期所需的公共边界。"""

    def confirm_recovery(self, turn: ConfirmedTurn) -> bool:
        """由根会话核销已确认的轮次，返回答复是否属于当前会话。"""
        ...

    def take_exit_snapshot(self) -> "SessionExitSnapshot | None":
        """转交并释放结束事务冻结的事实；统一收尾消费一次，失败时直接丢弃。"""
        ...

    @property
    def context_usage(self) -> ContextUsageFeed:
        """提供随根会话存在的只读展示订阅，调用方负责取消订阅。"""
        ...

    @property
    def cid(self) -> str | None:
        """返回当前 conversation ID。"""
        ...

    @property
    def sid(self) -> str | None:
        """返回当前 session ID。"""
        ...

    @property
    def turn_count(self) -> int:
        """返回当前根会话已经开始的轮次数。"""
        ...

    @property
    def session_bound(self) -> bool:
        """返回当前会话是否已经绑定稳定坐标。"""
        ...

    @property
    def session_retired(self) -> bool:
        """返回当前会话是否已完成内核线程删除并退出可恢复生命周期。"""
        ...

    @property
    def fork_source_available(self) -> bool:
        """返回当前会话是否存在可分支输入。"""
        ...

    @property
    def history(self) -> ConversationHistoryPort:
        """返回根会话绑定的历史查询边界。"""
        ...

    def snapshot(self) -> dict[str, str]:
        """返回当前会话稳定坐标。"""
        ...

    def update_title(
        self,
        cid: str,
        sid: str,
        title: str,
        *,
        source: str = "kernel",
    ) -> bool:
        """更新当前会话标题并返回事件是否属于活动会话。"""
        ...

    async def reset(
        self,
        *,
        reason: str = "manual",
        source: str = "reset",
        title: str = "",
    ) -> dict[str, str]:
        """结束当前会话并创建新坐标。"""
        ...

    async def resume(
        self,
        record: dict[str, typing.Any],
        *,
        source: str = "resume",
        workspace_change: WorkspaceChangePort | None = None,
    ) -> dict[str, str] | None:
        """恢复指定历史会话。"""
        ...

    async def bind(
        self,
        cid: str,
        sid: str,
        *,
        source: str = "bind",
        workspace_change: WorkspaceChangePort | None = None,
    ) -> dict[str, str] | None:
        """绑定指定会话坐标。"""
        ...

    async def end(self, *, reason: SessionEndReason) -> None:
        """结束当前根会话生命周期。"""
        ...

    def bind_session_runtime_close(self, callback: typing.Callable[[str, str], typing.Awaitable[None]]) -> None:
        """绑定前端 Turn owner 的永久会话封锁回调。"""
        ...

    async def delete_current(self, request_id: str) -> SessionDeletionResult:
        """删除当前根会话并返回内核线程与宿主记录清理的类型化结果。"""
        ...

    async def delete_session(
        self,
        cid: str,
        sid: str,
        request_id: str,
    ) -> SessionDeletionResult:
        """按冻结坐标请求删除；非当前根会话返回明确结果。"""
        ...

    async def recover_delete(self, request_id: str) -> SessionDeletionResult:
        """查询并继续完成尚未确定的删除请求。"""
        ...

    async def archive_current(self) -> dict[str, typing.Any]:
        """归档并结束当前根会话。"""
        ...

    async def archive(self, cid: str, sid: str) -> dict[str, typing.Any]:
        """归档指定的非当前会话。"""
        ...

    def assistant_reply_snapshot(self) -> AssistantReplySnapshot | None:
        """返回最近一次完整 assistant 回复的稳定快照。"""
        ...


if __name__ == '__main__':
    pass
