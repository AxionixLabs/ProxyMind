# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import contextlib
import os
import types
import typing
from dataclasses import (
    dataclass,
    field,
)
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    Field,
    ValidationError,
)

from metadata import const
from protocol.eidos.events import (
    Events,
    Notification,
    ThreadStream,
)
from protocol.eidos.receipts import (
    ReceiptStore,
    TurnSubmission,
)
from protocol.eidos.requests import (
    Handler,
    ServerRequests,
)
from protocol.schema import eidos
from protocol.schema.json_value import JsonObject
from protocol.eidos.errors import (
    EidosError,
    UnauthorizedError,
)
from protocol.eidos.connection import Connection

KERNEL_VERSION = const.KERNEL_VERSION
Response = typing.TypeVar("Response", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class EidosConfig:
    """每次连接固化的进程、能力与资源边界。"""

    server_bin: str = ""
    home: str = ""
    cwd: str | None = None
    config_overrides: tuple[str, ...] = field(default=(), repr=False)
    env: dict[str, str] | None = field(default=None, repr=False)
    expected_version: str | None = None
    tool_capabilities: JsonObject | None = None
    required_capabilities: tuple[str, ...] = ()
    callback_timeout: float = 120
    request_timeout: float = 30
    receipts: ReceiptStore | None = None
    server_url: str | None = None
    server_token: str | None = field(default=None, repr=False)
    standard_form_input: bool = False
    token_provider: typing.Callable[[str | None], typing.Awaitable[str]] | None = field(default=None, repr=False)

    @property
    def cloud(self) -> bool:
        """由云端托管配置和登录凭据的连接。"""
        return self.token_provider is not None


class Handshake(BaseModel):
    """初始化回执同时约束协议、程序版本和已启用能力。"""

    homeDirectory: str
    protocolVersion: int = Field(strict=True, gt=0)
    minProtocolVersion: int = Field(strict=True, gt=0)
    supportedCapabilities: list[str]
    enabledCapabilities: list[str]
    userAgent: str
    serverInfo: dict[str, str] | None = None


class EidosClient:
    """单进程客户端，读循环独立于界面与服务端反向调用。"""

    def __init__(self, config: EidosConfig, *, handler: Handler | None = None) -> None:
        """显式传入的回执由调用者管理。"""
        self.config = config
        self.receipts = config.receipts or ReceiptStore()
        self.events = Events()
        self.interactions = ServerRequests(handler, self.receipts, config.callback_timeout)
        self.connection = Connection(self._incoming, self._disconnect)
        self.closing: set[asyncio.Task[None]] = set()
        self.initialized = False

    async def __aenter__(self) -> typing.Self:
        """打开独占的本地连接。"""
        try:
            await self.start()
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: types.TracebackType | None) -> None:
        """等待所有通信资源回收。"""
        await self.close()

    async def start(self) -> None:
        """使用本次连接限定的环境变量，不透传宿主凭据。"""
        config = self.config
        if config.server_url is not None:
            if config.env is not None or config.home or config.cwd or config.server_bin or config.config_overrides:
                raise EidosError("远端连接禁止携带本地启动配置")
            if config.token_provider is None:
                await self.connection.connect(config.server_url, config.server_token, config.request_timeout)
                return
            address = urlsplit(config.server_url)
            if config.server_token is not None or address.scheme != "wss" or address.path != "/v1/eidos/ws":
                raise EidosError("Invalid Cloud connection settings.")
            # 仅在升级阶段重试，已写入的任务绝不重发。
            rejected = None
            for attempt in range(2):
                token = await config.token_provider(rejected)
                if not token:
                    raise UnauthorizedError("Sign in to Cloud with /env.")
                try:
                    await self.connection.connect(config.server_url, token, config.request_timeout)
                    return
                except UnauthorizedError:
                    if attempt:
                        raise
                    rejected = token
            return
        if config.cloud or config.server_token is not None or not config.home or not config.server_bin:
            raise EidosError("本地连接必须提供内核和状态目录，禁止携带远端令牌")
        home = Path(config.home).resolve()
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        env = dict(config.env) if config.env is not None else {
            key: value for key, value in os.environ.items()
            if key.upper() in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "LANG", "HOME", "USERPROFILE"}
        }
        env["AGENT_HOME"] = str(home)
        await self.connection.start(config.server_bin, config.config_overrides, config.cwd, env)

    async def initialize(self) -> Handshake:
        """协商能力，不允许将未经确认的交互请求转给界面。"""
        if self.initialized:
            raise EidosError("连接已初始化")
        tools = dict(self.config.tool_capabilities or {})
        if self.interactions.handler:
            tools.setdefault("approvals", True)
        elif any(tools.get(k) for k in ("userInput", "dynamicTools", "approvals")):
            raise EidosError("缺少宿主交互处理器")
        extensions: JsonObject = {"agent/tools": tools}
        if self.config.standard_form_input:
            if self.config.server_url is not None or tools.get("userInput") is not True or tools.get("approvals") is not True:
                raise EidosError("标准表单需要本地交互与审批能力")
            extensions["openai/standard-form-input"] = {}
        try:
            reply = await self.request("initialize", {
                "clientInfo": {"name": const.APP_NAME, "title": const.APP_DESC, "version": const.APP_VERSION},
                "capabilities": {"experimentalApi": True, "extensions": extensions},
            }, response_model=Handshake)
        except ValidationError as exc:
            raise EidosError("内核初始化响应无效") from exc
        enabled = set(reply.enabledCapabilities)
        compatible = reply.minProtocolVersion <= const.KERNEL_PROTOCOL_VERSION <= reply.protocolVersion
        if not compatible or not enabled.issubset(reply.supportedCapabilities):
            raise EidosError("内核协议不兼容")
        if self.config.server_url is None and Path(reply.homeDirectory).resolve() != Path(self.config.home).resolve():
            raise EidosError("内核状态目录不匹配")
        if missing := set(self.config.required_capabilities) - enabled:
            raise EidosError(f"未协商必需能力 {sorted(missing)}")
        if self.config.expected_version:
            version = (reply.serverInfo or {}).get("version") or reply.userAgent.partition("/")[2].split(" ")[0]
            if version != self.config.expected_version:
                raise EidosError(f"内核版本不匹配 {version}")
        self.interactions.enabled = {name for name in enabled if tools.get(name) is True}
        await self.connection.send({"method": "initialized"})
        self.initialized = True
        return reply

    async def request(self, method: str, params: JsonObject, *, response_model: type[Response]) -> Response:
        """只向宿主暴露完成协议校验的响应。"""
        if not self.initialized and method != "initialize":
            raise EidosError("连接未初始化")
        data = await self.connection.request(method, params, self.config.request_timeout)
        return response_model.model_validate(data)

    def _incoming(self, method: str, params: JsonObject, rid: int | str | None) -> None:
        """反向请求独立调度，通知按线程或轮次分流。"""
        if rid is not None:
            self.interactions.submit(self.connection, rid, method, params)
        else:
            if method in ("serverRequest/resolved", "turn/completed"):
                self._cancel(method, params)
            self.events.route(method, params)

    def _cancel(self, method: str = "", params: JsonObject | None = None) -> None:
        """保留已取消交互直到清理完成，避免先关闭回执库。"""
        for task in self.interactions.cancel(method, params):
            self.closing.add(task)
            task.add_done_callback(self.closing.discard)

    def _disconnect(self) -> None:
        """唤醒订阅者并撤回未决审批。"""
        self._cancel()
        self.events.close()

    async def close(self) -> None:
        """退出进程后再释放自有的回执库。"""
        await self.connection.close()
        if self.closing:
            await asyncio.gather(*self.closing, return_exceptions=True)
        if self.config.receipts is None:
            self.receipts.close()

    async def next_notification(self) -> Notification:
        """读取未由任务独占的事件。"""
        return await self.events.general.get()

    async def next_turn_notification(self, turn_id: str) -> Notification:
        """只消费指定轮次的通知。"""
        event = await self.events.turns[turn_id][1].get()
        if isinstance(event.payload, eidos.TurnCompletedNotification):
            self.unregister_turn_notifications(turn_id)
        return event

    async def wait_for_turn_completed(self, turn_id: str) -> eidos.TurnCompletedNotification:
        """不需要增量展示时只等待目标轮次终态。"""
        try:
            while True:
                event = await self.next_turn_notification(turn_id)
                if isinstance(event.payload, eidos.TurnCompletedNotification):
                    return event.payload
        finally:
            self.unregister_turn_notifications(turn_id)

    def register_turn_notifications(self, thread_id: str, turn_id: str) -> None:
        """重连时只订阅已知线程和轮次，不重发输入。"""
        self.events.reserve(thread_id)
        try:
            self.events.bind(thread_id, turn_id)
        finally:
            self.events.starting.pop(thread_id, None)

    def unregister_turn_notifications(self, turn_id: str) -> None:
        """释放轮次队列。"""
        if subscription := self.events.turns.pop(turn_id, None):
            subscription[1].close()

    def register_goal_operation(self, thread_id: str) -> ThreadStream:
        """在目标开始前订阅该线程的全部物理轮次。"""
        self.events.check_available(thread_id)
        stream = ThreadStream(thread_id)
        self.events.threads[thread_id] = stream
        return stream

    def unregister_goal_operation(self, route: ThreadStream) -> None:
        """关闭线程订阅。"""
        if self.events.threads.get(route.thread_id) is route:
            del self.events.threads[route.thread_id]
        route.close()

    async def next_goal_notification(self, route: ThreadStream) -> Notification:
        """读取逻辑任务的下一个事件。"""
        return await route.get()

    async def cancel_goal_operation(self, route: ThreadStream) -> None:
        """先阻止目标继续推进，再中断当前轮次。"""
        with contextlib.suppress(EidosError):
            await self.request("thread/goal/set", {"threadId": route.thread_id, "status": "paused"},
                               response_model=eidos.ThreadGoalSetResponse)
        if route.active:
            await self.turn_interrupt(route.thread_id, route.active)

    async def thread_start(self, params: JsonObject) -> eidos.ThreadStartResponse:
        """创建本地线程。"""
        return await self.request("thread/start", params, response_model=eidos.ThreadStartResponse)

    async def thread_resume(self, thread_id: str, params: JsonObject) -> eidos.ThreadResumeResponse:
        """恢复持久线程。"""
        return await self.request("thread/resume", {**params, "threadId": thread_id}, response_model=eidos.ThreadResumeResponse)

    async def thread_fork(self, thread_id: str, params: JsonObject) -> eidos.ThreadForkResponse:
        """按内核边界创建分支。"""
        return await self.request("thread/fork", {**params, "threadId": thread_id}, response_model=eidos.ThreadForkResponse)

    async def thread_read(self, thread_id: str, include_turns: bool = False) -> eidos.ThreadReadResponse:
        """按需读取线程和历史轮次。"""
        return await self.request("thread/read", {"threadId": thread_id, "includeTurns": include_turns},
                                  response_model=eidos.ThreadReadResponse)

    async def thread_compact(self, thread_id: str) -> None:
        """启动压缩，结果经事件返回。"""
        await self.request("thread/compact/start", {"threadId": thread_id}, response_model=eidos.ThreadCompactStartResponse)

    async def replace_tools(self, thread_id: str, tools: list[JsonObject]) -> None:
        """按本次授权替换动态工具。"""
        await self.request("thread/tools/replace", {"threadId": thread_id, "dynamicTools": tools}, response_model=eidos.Record)

    async def update_settings(self, thread_id: str, settings: JsonObject) -> None:
        """更新可热切换的线程设置。"""
        await self.request("thread/settings/update", {**settings, "threadId": thread_id}, response_model=eidos.Record)

    async def import_history(self, thread_id: str, messages: list[dict[str, str]]) -> None:
        """只导入已验证的用户和助手文本，拒绝指令与工具调用。"""
        items: list[JsonObject] = []
        for message in messages:
            role, text = message.get("role"), message.get("content")
            if set(message) != {"role", "content"} or role not in ("user", "assistant") or not text or not text.strip():
                raise ValueError("历史消息格式不正确")
            kind = "input_text" if role == "user" else "output_text"
            items.append({"type": "message", "role": role, "content": [{"type": kind, "text": text}]})
        if not items:
            raise ValueError("缺少历史消息")
        await self.request("thread/inject_items", {"threadId": thread_id, "items": items}, response_model=eidos.Record)

    async def turn_interrupt(self, thread_id: str, turn_id: str) -> None:
        """中断指定轮次，仍由调用者确认终态。"""
        await self.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id},
                           response_model=eidos.TurnInterruptResponse)

    async def turn_start(self, tid: str, items: list[JsonObject], params: JsonObject | None = None) -> eidos.TurnStartResponse:
        """先订阅再发送，避免遗漏先于启动回执的事件。"""
        self.events.reserve(tid)
        try:
            reply = await self.request("turn/start", {**(params or {}), "threadId": tid, "input": items},
                                       response_model=eidos.TurnStartResponse)
            self.events.bind(tid, reply.turn.id)
            return reply
        finally:
            self.events.starting.pop(tid, None)

    async def submit_once(self, tid: str, token: str, items: list[JsonObject], params: JsonObject) -> TurnSubmission:
        """普通轮次只提交一次，未知结果由宿主根据历史对账。"""
        key = ("turn", tid, token)
        prior = self.receipts.claim(key, {**params, "threadId": tid, "input": items})
        if prior:
            return TurnSubmission(prior.turn_id, False)
        turn = (await self.turn_start(tid, items, params)).turn
        self.receipts.record(key, "accepted", turn.id, {"turnId": turn.id})
        return TurnSubmission(turn.id, True)

    async def review_once(self, tid: str, token: str, target: JsonObject) -> TurnSubmission:
        """行内审查与普通轮次共用占位记录和订阅边界。"""
        key = ("turn", tid, token)
        params: JsonObject = {"threadId": tid, "target": target}
        self.events.reserve(tid)
        try:
            if prior := self.receipts.claim(key, params):
                return TurnSubmission(prior.turn_id, False)
            result = await self.request("review/start", params, response_model=eidos.ReviewStartResponse)
            if result.review_thread_id != tid:
                raise EidosError("行内审查返回了其他线程")
            uid = result.turn.id
            self.events.bind(tid, uid)
            self.receipts.record(key, "accepted", uid, {"turnId": uid})
            return TurnSubmission(uid, True)
        finally:
            self.events.starting.pop(tid, None)


if __name__ == '__main__':
    pass
