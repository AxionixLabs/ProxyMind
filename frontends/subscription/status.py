# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing
from dataclasses import (
    dataclass,
    field,
)

from agent.ports import ProtocolCommandClient
from agent.protocol import SteerTurnInput
from infrastructure.mcp.errors import redact_external_text
from observability import (
    observe,
    observe_exception,
)
from protocol.schema.stream_events import (
    StreamEvent,
    TurnInputAcceptedEvent,
    TurnInputDiscardedEvent,
)
from .client import AgentClient
from .models import (
    AgentForwardRequest,
    AgentSessionRuntime
)
from .wire import build_envelope

CancelReason = typing.Literal[
    "user_interrupted",
    "message_deleted",
    "client_shutdown",
]


@dataclass(slots=True)
class PendingReceipt:
    """同一连接只投递一次，收到确认前保留原信封以备重连。"""
    session_id: str
    envelope: dict[str, typing.Any]
    sent: bool = False
    sealed: bool = False


@dataclass(slots=True)
class TaskProgress:
    """只映射当前轮次的可公开正文与工具名称，不转发参数、命令输出或思考内容。"""

    outbox: "AgentStatusOutbox"
    request: AgentForwardRequest
    session_id: str
    sequence: int = 0
    inputs: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    settled: set[str] = field(default_factory=set)

    def __call__(self, kind: str, text: str, item_id: str) -> None:
        """合并尚未发送的短文本，按实际入队顺序分配连续事件号。"""
        if kind not in {"text.delta", "tool.started", "tool.completed"} or not text:
            return
        if kind != "text.delta" and not 1 <= len(item_id) <= 256:
            return
        parts = [text[:256]] if kind != "text.delta" else [
            text[i:i+8192] for i in range(0, len(text), 8192)
        ]
        for part in parts:
            pending = self.outbox.pending
            if pending and kind == "text.delta":
                last = pending[next(reversed(pending))]
                previous = last.envelope["payload"]
                if (not last.sealed and last.session_id == self.session_id
                        and last.envelope["type"] == "task.event"
                        and previous["call_id"] == self.request.call_id and previous["type"] == kind
                        and len(previous["text"]) + len(part) <= 8192):
                    previous["text"] += part
                    continue
            # 离线缓冲满时略过可选进度，完整终答和控制回执永远优先。
            if len(pending) >= 1024:
                return
            self.sequence += 1
            self.outbox.enqueue("task.event", self.request, session_id=self.session_id, payload={
                "seq": self.sequence, "type": kind, "text": part,
                **({"tool_id": item_id} if kind != "text.delta" else {}),
            })
        self.outbox.schedule()

    def _resolve(self, key: str, status: typing.Literal["committed", "retry", "uncertain"]) -> None:
        """每条追加输入只结算一次，网络重放复用原回执。"""
        if key not in self.inputs or key in self.settled:
            return
        self.settled.add(key)
        self.outbox.enqueue("task.input", self.request, session_id=self.session_id, payload={
            "request_id": key, "status": status,
        })
        self.outbox.schedule()

    def observe_input(self, event: StreamEvent) -> None:
        """仅将内核历史中已观察到的输入视为已提交。"""
        if event.turn_id != self.request.payload["turn_id"]:
            return
        if isinstance(event, TurnInputAcceptedEvent):
            self._resolve(event.client_message_id, "committed")
        elif isinstance(event, TurnInputDiscardedEvent):
            self._resolve(event.client_message_id, "retry")

    def submit_input(self, client: ProtocolCommandClient, value: SteerTurnInput) -> None:
        """把追加输入交给内核控制通道，不阻塞 WebSocket 收件和审批。"""
        key = value.client_message_id
        if key in self.inputs:
            return

        async def submit() -> None:
            """明确拒收时允许用户再试，未知状态保留到轮次结束。"""
            try:
                result = await client.steer(
                    self.request.cid, self.request.sid, self.request.payload["turn_id"], value,
                )
            except (OSError, RuntimeError, ValueError) as error:
                observe_exception("agent.input.failed", error, level="WARNING")
                return
            if result is False:
                self._resolve(key, "retry")

        self.inputs[key] = asyncio.create_task(submit(), name="agent-input")

    async def close(self) -> None:
        """本轮终态之前结清所有未收回执的输入，禁止自动补发内核命令。"""
        for key, task in self.inputs.items():
            self._resolve(key, "uncertain")
            if not task.done():
                task.cancel()
        if self.inputs:
            await asyncio.gather(*self.inputs.values(), return_exceptions=True)


class AgentStatusOutbox(object):
    """按顺序保存本地执行事件与结果，重连后先重放旧消息。"""

    def __init__(self) -> None:
        """初始化会话绑定、待确认终态和发送锁。"""
        self.pending: dict[str, PendingReceipt] = {}
        self.active: dict[str, TaskProgress] = {}
        self._sender: asyncio.Task[None] | None = None
        self._binding: tuple[AgentClient, typing.Any, AgentSessionRuntime] | None = None
        self._session_id: str | None = None
        self._send_lock = asyncio.Lock()

    def bind(
        self,
        client: AgentClient,
        connection: typing.Any,
        runtime: AgentSessionRuntime,
    ) -> None:
        """绑定当前连接并异步补发属于该会话的终态。"""
        if self._session_id is not None and self._session_id != runtime.session_id:
            stale_ids = [
                message_id
                for message_id, pending in self.pending.items()
                if pending.session_id != runtime.session_id
            ]
            for message_id in stale_ids:
                self.pending.pop(message_id, None)
            if stale_ids:
                observe(
                    "agent.status.dropped",
                    reason="session_reopened",
                    count=len(stale_ids),
                )
        self._session_id = runtime.session_id
        self._binding = (client, connection, runtime)
        for pending in self.pending.values():
            pending.sent = False
        self.schedule()

    def schedule(self) -> None:
        """合并同一事件循环内的发送请求，内核事件处理不等待网络。"""
        if self._binding is None or not self.pending or self._sender and not self._sender.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return None
        self._sender = loop.create_task(self.flush(), name="agent-status-outbox-flush")

    def unbind(self) -> None:
        """移除已断开的连接。"""
        self._binding = None

    def acknowledge(self, message_id: str) -> None:
        """收到服务端 ACK 后移除对应终态。"""
        if self.pending.pop(str(message_id or ""), None) is not None:
            observe("agent.status.acked", message_id=message_id)

    async def completed(
        self,
        request: AgentForwardRequest,
        *,
        session_id: str,
        result: str,
    ) -> None:
        """登记任务成功终态并尝试发送。"""
        await self._queue("task.completed", request, session_id=session_id, payload={"result": result})

    async def started(self, request: AgentForwardRequest, *, session_id: str) -> TaskProgress:
        """确保断线时开始回执仍排在执行事件之前。"""
        progress = TaskProgress(self, request, session_id)
        self.active[request.call_id] = progress
        await self._queue("task.started", request, session_id=session_id, payload={})
        return progress

    async def failed(
        self,
        request: AgentForwardRequest,
        *,
        session_id: str,
        error: BaseException,
    ) -> None:
        """登记任务异常及对应的失败终态。"""
        await self._queue(
            "task.failed",
            request,
            session_id=session_id,
            payload={
                "error": {
                    "type": type(error).__name__,
                    "message": redact_external_text(str(error))[:16384],
                }
            },
        )

    async def cancelled(
        self,
        request: AgentForwardRequest,
        *,
        session_id: str,
        reason: CancelReason,
    ) -> None:
        """登记任务取消原因并尝试发送。"""
        await self._queue(
            "task.cancelled",
            request,
            session_id=session_id,
            payload={"reason": reason},
        )

    async def _queue(
        self, message_type: str, request: AgentForwardRequest, *,
        session_id: str, payload: dict[str, typing.Any],
    ) -> None:
        """将回执和之前的进度按顺序交给当前连接。"""
        if message_type in {"task.completed", "task.cancelled", "task.failed"}:
            progress = self.active.pop(request.call_id, None)
            if progress is not None:
                await progress.close()
        self.enqueue(message_type, request, session_id=session_id, payload=payload)
        await self.flush()

    def enqueue(
        self,
        message_type: str,
        request: AgentForwardRequest,
        *,
        session_id: str,
        payload: dict[str, typing.Any],
    ) -> None:
        """保留未确认消息，禁止跨会话发送。"""
        if self._session_id is not None and self._session_id != session_id:
            return
        envelope = build_envelope(
            message_type,
            session_id,
            cid=request.cid,
            sid=request.sid,
            payload={"call_id": request.call_id, **payload},
        )
        message_id = str(envelope["message_id"])
        self.pending[message_id] = PendingReceipt(
            session_id=session_id,
            envelope=envelope,
        )

    async def flush(self) -> None:
        """每次切换连接时重放所有未确认消息，发送失败后停止越序投递。"""
        async with self._send_lock:
            while self._binding is not None:
                client, connection, runtime = self._binding
                pending = next((p for p in self.pending.values() if not p.sent), None)
                if pending is None or pending.session_id != runtime.session_id:
                    break
                pending.sent = True
                pending.sealed = True
                try:
                    async with asyncio.timeout(10):
                        await client.send_json(connection, pending.envelope)
                except Exception as error:
                    observe_exception("agent.status.send_failed", error, level="WARNING")
                    if self._binding and self._binding[1] is connection:
                        self.unbind()
                        await connection.close()
                        break


if __name__ == '__main__':
    pass
