# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import json
import typing
from collections import deque

from protocol.eidos.receipts import ReceiptStore
from protocol.schema.json_value import JsonObject
from protocol.eidos.errors import (
    EidosError,
    TransportClosedError,
)
from protocol.eidos.connection import Connection

Handler = typing.Callable[[str, JsonObject], typing.Awaitable[JsonObject]]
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
            async with asyncio.timeout(self.timeout) as deadline:
                result = await self.handler(method, params)
            if rid not in self.tasks:
                return
            if deadline.expired():
                raise TimeoutError
            if key is not None and isinstance(turn, str):
                if not isinstance(result.get("success"), bool) or not isinstance(result.get("contentItems"), list):
                    raise ValueError("工具回执无效")
                self.receipts.record(key, "succeeded" if result["success"] else "failed", turn, result)
            reply["result"] = result
        except Exception:
            # 不向服务端转发可能包含本机路径或凭据的异常内容。
            reply["error"] = {"code": -32603, "message": "Host request failed"}
        if self.tasks.pop(rid, None) is not None:
            self.recent.append(rid)
            try:
                await connection.send(reply)
            except TransportClosedError:
                return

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
