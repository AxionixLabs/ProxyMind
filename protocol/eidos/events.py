# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
from dataclasses import dataclass

from protocol.schema import eidos
from protocol.schema.json_value import JsonObject
from protocol.eidos.errors import (
    EidosError,
    TransportClosedError,
)


@dataclass(frozen=True, slots=True)
class Notification:
    """经过方法与参数校验的服务端通知。"""

    method: str
    payload: eidos.Record


class Inbox:
    """单消费者队列，关闭时先排空已收到的消息。"""

    def __init__(self) -> None:
        """按需分配队列，限制未消费的事件数量。"""
        self.queue: asyncio.Queue[Notification | None] = asyncio.Queue(8192)
        self.closed = False

    def put(self, event: Notification) -> None:
        """同步投递，溢出时由连接统一处理。"""
        if not self.closed:
            self.queue.put_nowait(event)

    async def get(self) -> Notification:
        """等待下一条通知或断线。"""
        if not self.closed or not self.queue.empty():
            event = await self.queue.get()
            if event is not None:
                return event
        raise TransportClosedError("事件流已结束")

    def close(self) -> None:
        """唤醒当前等待者。"""
        self.closed = True
        if self.queue.empty():
            self.queue.put_nowait(None)


class ThreadStream(Inbox):
    """同一个逻辑目标可能先后启动多个轮次。"""

    def __init__(self, thread_id: str) -> None:
        """订阅在目标或命令提交前建立。"""
        super().__init__()
        self.thread_id = thread_id
        self.active: str | None = None
        self.completed_turn: eidos.Turn | None = None
        self.status: eidos.ThreadGoalStatus | None = None
        self.cleared = False

    def put(self, event: Notification) -> None:
        """在消费前记录真实终态，以便中断期间对账。"""
        data = event.payload
        if isinstance(data, eidos.TurnStartedNotification):
            self.active = data.turn.id
        elif isinstance(data, eidos.TurnCompletedNotification) and self.active == data.turn.id:
            self.active = None
            self.completed_turn = data.turn
        elif isinstance(data, eidos.ThreadGoalUpdatedNotification):
            self.status = data.goal.status
        elif isinstance(data, eidos.ThreadGoalClearedNotification):
            self.cleared = True
        super().put(event)

    def is_finished(self) -> bool:
        """仅在目标和最后轮次都已收束时确认结束。"""
        return self.active is None and self.completed_turn is not None and (
            self.cleared or self.status not in (None, eidos.ThreadGoalStatus.active)
        )


class Events:
    """全局、线程和单轮事件各有唯一去向，禁止重复积压。"""

    def __init__(self) -> None:
        """按连接隔离订阅。"""
        self.general = Inbox()
        self.threads: dict[str, ThreadStream] = {}
        self.turns: dict[str, tuple[str, Inbox]] = {}
        self.starting: dict[str, list[tuple[str, Notification]]] = {}

    def check_available(self, thread: str) -> None:
        """同一线程最多只能由一个订阅者消费。"""
        if self.general.closed:
            raise TransportClosedError("事件流已结束")
        if thread in self.starting or thread in self.threads or any(t == thread for t, _ in self.turns.values()):
            raise EidosError("当前线程已订阅")

    def reserve(self, thread: str) -> None:
        """暂存早于启动回执到达的通知。"""
        self.check_available(thread)
        self.starting[thread] = []

    def bind(self, thread: str, turn: str) -> None:
        """将缓冲中属于本次启动的事件按原顺序转交。"""
        if not turn or turn in self.turns:
            raise EidosError("无效或重复的轮次标识")
        inbox = Inbox()
        for uid, event in self.starting.pop(thread):
            if uid == turn:
                inbox.put(event)
        if self.general.closed:
            inbox.close()
        self.turns[turn] = (thread, inbox)

    def route(self, method: str, params: JsonObject) -> None:
        """未知通知不干扰协议扩展，已知通知严格按对应类型解析。"""
        model = eidos.EVENTS.get(method)
        if model is None:
            return
        event = Notification(method, model.model_validate(params))
        thread = params.get("threadId")
        turn = params.get("turnId")
        if isinstance(event.payload, (eidos.TurnStartedNotification, eidos.TurnCompletedNotification)):
            turn = event.payload.turn.id
        if isinstance(thread, str) and thread in self.threads and (
            turn or method in ("thread/goal/updated", "thread/goal/cleared")
        ):
            self.threads[thread].put(event)
        elif isinstance(turn, str) and turn in self.turns:
            owner, channel = self.turns[turn]
            if thread == owner:
                channel.put(event)
        elif isinstance(thread, str) and thread in self.starting and isinstance(turn, str):
            if len(self.starting[thread]) >= 8192:
                raise EidosError("启动期间未消费的通知过多")
            self.starting[thread].append((turn, event))
        else:
            self.general.put(event)

    def close(self) -> None:
        """通知连接的所有消费者退出。"""
        self.general.close()
        for _, inbox in self.turns.values():
            inbox.close()
        for channel in self.threads.values():
            channel.close()


if __name__ == '__main__':
    pass
