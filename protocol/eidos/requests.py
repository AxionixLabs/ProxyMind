# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import json
import typing
from collections import deque
from dataclasses import dataclass

from protocol.eidos.receipts import ReceiptStore
from protocol.schema.json_value import JsonObject
from protocol.eidos.errors import (
    EidosError,
    TransportClosedError,
)
from protocol.eidos.connection import Connection


@dataclass(frozen=True, slots=True, repr=False)
class ServerReply:
    """将本地一次性写入通知与线上 JSON 分离，通知只在当前请求仍有效且写入成功时调用。"""

    result: JsonObject
    on_sent: typing.Callable[[], None]


Handler = typing.Callable[[str, JsonObject], typing.Awaitable[JsonObject | ServerReply]]
CAPABILITY = {
    "item/commandExecution/requestApproval": "approvals",
    "item/fileChange/requestApproval": "approvals",
    "item/permissions/requestApproval": "approvals",
    "item/tool/call": "dynamicTools",
    "item/tool/requestUserInput": "userInput",
    "mcpServer/elicitation/request": "approvals",
}


class ServerRequests:
    """每个反向请求独立等待宿主，撤销和发送结果互斥。"""

    def __init__(self, handler: Handler | None, receipts: ReceiptStore, timeout: float) -> None:
        """能力协商成功后才接收已授权的请求。"""
        self.handler = handler
        self.receipts = receipts
        self.timeout = timeout
        self.enabled: set[str] = set()
        self.tasks: dict[int | str, tuple[JsonObject, asyncio.Task[None]]] = {}
        self.recent: deque[str | int] = deque(maxlen=2048)

    def submit(self, connection: Connection, rid: int | str, method: str, params: JsonObject) -> None:
        """只投递任务，读协程可继续接收中断回执。"""
        if rid in self.tasks or rid in self.recent:
            return
        if len(self.tasks) >= 64:
            raise EidosError("待处理的请求过多")
        task = asyncio.create_task(self._answer(connection, rid, method, params), name="eidos-interaction")
        self.tasks[rid] = (params, task)

    async def _answer(self, connection: Connection, rid: int | str, method: str, params: JsonObject) -> None:
        """只有仍持有请求号的交互能够提交一次回复。"""
        reply: JsonObject = {"id": rid}
        on_sent = None
        loop = asyncio.get_running_loop()
        expires = loop.time() + self.timeout
        try:
            if not self.handler or CAPABILITY.get(method) not in self.enabled:
                raise EidosError("未授权的交互")
            key = None
            turn = params.get("turnId")
            if method == "item/tool/call":
                thread, call = params.get("threadId"), params.get("callId")
                if not isinstance(thread, str) or not isinstance(turn, str) or not isinstance(call, str) or not turn or not call:
                    raise ValueError("缺少工具标识")
                key = ("tool", thread, json.dumps([turn, call]))
                if self.receipts.claim(key, params):
                    raise EidosError("重复调用")
            async with asyncio.timeout_at(expires) as deadline:
                result = await self.handler(method, params)
            if rid not in self.tasks:
                return
            if deadline.expired():
                raise TimeoutError
            if isinstance(result, ServerReply):
                if method != "item/tool/requestUserInput":
                    raise ValueError("该请求不支持写入通知")
                on_sent, result = result.on_sent, result.result
            if key is not None and isinstance(turn, str):
                if not isinstance(result.get("success"), bool) or not isinstance(result.get("contentItems"), list):
                    raise ValueError("工具回执无效")
                self.receipts.record(key, "succeeded" if result["success"] else "failed", turn, result)
            reply["result"] = result
        except Exception:
            # 不向服务端转发可能包含本机路径或凭据的异常内容。
            reply["error"] = {"code": -32603, "message": "Host request failed"}
        # 写入期间仍可能收到撤销或断线通知，保留请求归属直到连接解除背压。
        pending = self.tasks.get(rid)
        if pending is None:
            return
        try:
            await connection.send(reply)
        except TransportClosedError:
            return
        finally:
            owned = self.tasks.get(rid) is pending
            if owned:
                del self.tasks[rid]
                self.recent.append(rid)
        if on_sent is not None and owned and not connection.closed and loop.time() < expires:
            try:
                on_sent()
            except Exception as error:
                # 回复已经发出，不能因本地显示失败重发或泄露回答内容。
                loop.call_exception_handler({"message": f"内核回复写入通知失败 ({type(error).__name__})"})

    def cancel(self, method: str = "", params: JsonObject | None = None) -> list[asyncio.Task[None]]:
        """按请求或轮次撤销，断线时撤销全部交互并丢弃迟到回执。"""
        cancelled: list[asyncio.Task[None]] = []
        for rid, (request, task) in tuple(self.tasks.items()):
            if params is not None:
                if method == "serverRequest/resolved":
                    if params.get("requestId") != rid:
                        continue
                else:
                    turn = params.get("turn")
                    if not isinstance(turn, dict) or turn.get("id") != request.get("turnId") or (
                        params.get("threadId") != request.get("threadId")
                    ):
                        continue
            del self.tasks[rid]
            self.recent.append(rid)
            task.cancel()
            cancelled.append(task)
        return cancelled


if __name__ == '__main__':
    pass
