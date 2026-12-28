# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import typing

from websockets.asyncio.client import ClientConnection

from agent.ports import SubscriptionHost
from observability import observe
from protocol.client.payload import request_llm_conf
from .client import AgentClient
from .forwarding import AgentForwardHandler
from .models import (
    AgentForwardRequest,
    AgentSessionRuntime,
    AgentLiveStatus,
)

ReadyCallback = typing.Callable[[], None]

ConnectedCallback = typing.Callable[
    [AgentClient, ClientConnection, AgentSessionRuntime, AgentLiveStatus], None
]

DisconnectedCallback = typing.Callable[[], None]

AckCallback = typing.Callable[[str], None]

AGENT_WS_READY_TIMEOUT_SEC: typing.Final[float] = 15.0

_REFRESH_ERROR_CODES: typing.Final[set[str]] = {
    "AGENT_TOKEN_INVALID",
    "AGENT_WS_SCOPE_INVALID",
    "AGENT_WS_SESSION_MISMATCH",
    "AGENT_WS_DEVICE_MISMATCH",
}

_REOPEN_ERROR_CODES: typing.Final[set[str]] = {
    "AGENT_SESSION_NOT_FOUND",
    "AGENT_SESSION_OFFLINE",
    "AGENT_SESSION_NOT_CONNECTED",
    "AGENT_SESSION_UNRESOLVED",
    "AGENT_SESSION_AMBIGUOUS"
}

_ABORT_ERROR_CODES: typing.Final[set[str]] = {
    "AGENT_WS_PAYLOAD_INVALID",
    "AGENT_CLIENT_UNAUTHORIZED",
}


class AgentWsProtocolError(RuntimeError):
    """服务端通过 WS `error` 帧显式拒绝当前会话时抛出的异常。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        action: typing.Literal["reconnect", "reopen", "abort"] = "reconnect"
    ) -> None:
        """初始化当前组件的依赖和运行状态。"""
        super().__init__(f"{code}: {message}")

        self.code = code
        self.message_text = message
        self.action = action


def extract_message_seq(message: dict[str, typing.Any]) -> int | None:
    """只允许持久任务携带正整数序号，临时控制帧不得推进恢复水位。"""
    seq = message.get("seq")
    if message.get("type") in ("task.dispatch", "task.control"):
        if type(seq) is not int or not 0 < seq < 2**63:
            raise AgentWsProtocolError("AGENT_WS_INVALID_SEQUENCE", "invalid task sequence")
        return seq
    if seq is not None:
        raise AgentWsProtocolError("AGENT_WS_INVALID_SEQUENCE", "unexpected transient sequence")
    return None


def update_last_acked_seq(runtime: AgentSessionRuntime, seq: int | None) -> None:
    """仅在消息被成功处理后推进恢复水位。"""
    if isinstance(seq, int) and seq > runtime.last_acked_seq:
        runtime.last_acked_seq = seq


async def recv_json_or_stop(
    client: AgentClient,
    connection: ClientConnection,
    stop_event: asyncio.Event
) -> dict[str, typing.Any]:
    """在等待 WS 消息时同时响应退出信号。"""
    recv_task = asyncio.create_task(client.recv_json(connection))
    stop_task = asyncio.create_task(stop_event.wait())

    try:
        done, pending = await asyncio.wait(
            {recv_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        if stop_task in done:
            recv_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await recv_task
            raise asyncio.CancelledError

        return await recv_task
    finally:
        for task in (recv_task, stop_task):
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


async def sleep_or_stop(delay_sec: float, stop_event: asyncio.Event) -> None:
    """在退避等待期间同时响应退出信号。"""
    sleep_task = asyncio.create_task(asyncio.sleep(delay_sec))
    stop_task = asyncio.create_task(stop_event.wait())

    try:
        done, pending = await asyncio.wait(
            {sleep_task, stop_task},
            return_when=asyncio.FIRST_COMPLETED,
        )

        if stop_task in done:
            sleep_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sleep_task
            raise asyncio.CancelledError

        await sleep_task
    finally:
        for task in (sleep_task, stop_task):
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


async def build_runtime_llm_conf(host: SubscriptionHost) -> dict[str, typing.Any]:
    """基于当前偏好配置生成 `runtime.bind` 所需的 llm_conf。"""
    payload = await host.conversation.fresh_pref_config(ttl_sec=0.0)
    primary = request_llm_conf(payload)["primary"]
    return {
        "primary": {
            key: value
            for key, value in primary.items()
            if value
        }
    }


def parse_forward_request(
    runtime: AgentSessionRuntime,
    message: dict[str, typing.Any]
) -> AgentForwardRequest | None:
    """解析并校验服务端下发的 forward 请求。"""
    payload_raw = message.get("payload")
    payload = payload_raw if isinstance(payload_raw, dict) else {}

    session_id_raw = message.get("session_id")
    session_id = session_id_raw if isinstance(session_id_raw, str) else ""

    message_id_raw = message.get("message_id")
    message_id = message_id_raw if isinstance(message_id_raw, str) else ""

    call_id_raw = payload.get("call_id")
    call_id = call_id_raw if isinstance(call_id_raw, str) else ""

    cid_raw = message.get("cid")
    cid = cid_raw if isinstance(cid_raw, str) else None
    sid_raw = message.get("sid")
    sid = sid_raw if isinstance(sid_raw, str) else None

    if not message_id:
        observe("agent.forward.ignored", level="WARNING", reason="message_id_missing")
        return None
    if not session_id or session_id != runtime.session_id:
        raise AgentWsProtocolError(
            "AGENT_WS_SESSION_MISMATCH",
            f"task.dispatch session_id mismatch expected={runtime.session_id} actual={session_id or '-'}",
            action="reopen"
        )
    if not call_id:
        observe(
            "agent.forward.ignored",
            level="WARNING",
            reason="call_id_missing",
            message_id=message_id,
        )
        return None
    if not cid or not sid:
        observe(
            "agent.forward.ignored",
            level="WARNING",
            reason="conversation_ids_missing",
            call_id=call_id,
            message_id=message_id,
        )
        return None

    observe(
        "agent.forward.accepted",
        call_id=call_id,
        message_id=message_id,
        cid=cid,
        sid=sid,
    )
    return AgentForwardRequest(
        message_id=message_id,
        call_id=call_id,
        cid=cid,
        sid=sid,
        payload=payload
    )


async def handle_server_message(
    host: SubscriptionHost,
    client: AgentClient,
    connection: ClientConnection,
    runtime: AgentSessionRuntime,
    message: dict[str, typing.Any],
    live_status: AgentLiveStatus,
    forward_handler: AgentForwardHandler | None = None,
    *,
    on_ready: ReadyCallback | None = None,
    on_ack: AckCallback | None = None
) -> int | None:
    """按订阅协议处理一条服务端消息。"""
    current_seq = extract_message_seq(message)
    message_type = str(message.get("type") or "")

    if message_type == "ready":
        payload_raw = message.get("payload")
        payload = payload_raw if isinstance(payload_raw, dict) else {}

        runtime.ready_received = True

        if runtime.resume_pending:
            live_status.update("Restoring Subscription", "Waiting for task replay")
            return None
        if on_ready is not None:
            on_ready()

        live_status.update("Subscription Online", "Handshake complete, waiting for tasks")

        observe(
            "agent.ws.ready",
            heartbeat_interval_sec=payload.get("heartbeat_interval_sec"),
            heartbeat_timeout_sec=payload.get("heartbeat_timeout_sec"),
            resume_timeout_sec=payload.get("resume_timeout_sec"),
        )
        return current_seq

    if message_type == "ping":
        await client.send_pong(connection, session_id=runtime.session_id)
        observe("agent.ws.pong_sent", session_id=runtime.session_id)
        return current_seq

    if message_type == "replay.batch":
        payload = message.get("payload")
        if (not runtime.resume_pending or message.get("session_id") != runtime.session_id
                or not isinstance(payload, dict)):
            raise AgentWsProtocolError("AGENT_WS_INVALID_REPLAY", "unexpected replay batch")
        replayed = payload.get("messages")
        start = runtime.last_acked_seq + 1
        if (not isinstance(replayed, list) or len(replayed) > 500
                or runtime.replay_next_seq != start + len(replayed)
                or type(payload.get("from_seq")) is not int or payload["from_seq"] != start
                or type(payload.get("to_seq")) is not int or payload["to_seq"] != start + max(0, len(replayed) - 1)):
            raise AgentWsProtocolError("AGENT_WS_INVALID_REPLAY", "invalid replay bounds")
        for seq, item in enumerate(replayed, start):
            if (not isinstance(item, dict) or item.get("session_id") != runtime.session_id
                    or extract_message_seq(item) != seq):
                raise AgentWsProtocolError("AGENT_WS_INVALID_REPLAY", "discontinuous replay")

        live_status.update(
            "Replaying History", f"replay.batch × {len(replayed)}"
        )
        observe("agent.ws.replay", count=len(replayed))
        handled_seq = None
        for replay_message in replayed:
            handled_seq = await handle_server_message(
                host, client, connection, runtime, replay_message, live_status,
                forward_handler, on_ready=on_ready, on_ack=on_ack,
            )
        runtime.resume_pending = False
        runtime.replay_next_seq = None
        live_status.update("Subscription Online", "Task replay complete")
        if on_ready is not None:
            on_ready()
        return handled_seq

    if message_type == "resume.result":
        payload = message.get("payload")
        start = runtime.last_acked_seq + 1
        if (not runtime.resume_pending or not runtime.ready_received or runtime.replay_next_seq is not None
                or message.get("session_id") != runtime.session_id or not isinstance(payload, dict)
                or payload.get("resumable") is not True
                or type(payload.get("next_seq")) is not int or not start <= payload["next_seq"] <= start + 500
                or type(payload.get("replay_from_seq")) is not int or payload["replay_from_seq"] != start
                or type(payload.get("replay_to_seq")) is not int
                or payload["replay_to_seq"] != max(start, payload["next_seq"] - 1)):
            raise AgentWsProtocolError("AGENT_WS_INVALID_REPLAY", "inconsistent resume result")
        runtime.replay_next_seq = payload["next_seq"]
        live_status.update(
            "Resume Confirmed", "Server accepted resume, waiting for replay"
        )
        observe("agent.ws.resume.accepted", session_id=runtime.session_id)
        return current_seq

    if message_type == "resume.rejected":
        payload_raw = message.get("payload")
        payload = payload_raw if isinstance(payload_raw, dict) else {}
        code = str(payload.get("code") or "AGENT_RESUME_REJECTED").strip()
        message_text = str(payload.get("message") or "resume rejected").strip()

        observe(
            "agent.ws.resume.rejected",
            level="WARNING",
            code=code,
            message=message_text,
        )
        raise AgentWsProtocolError(code, message_text, action="reopen")

    if message_type == "task.dispatch":
        request = parse_forward_request(runtime, message)
        if request is None:
            raise AgentWsProtocolError("AGENT_WS_INVALID_DISPATCH", "invalid task dispatch")

        if forward_handler is None:
            raise RuntimeError("agent forward handler is required")
        await forward_handler.handle(
            host,
            client,
            connection,
            runtime,
            request,
            live_status
        )
        return current_seq

    if message_type == "task.control":
        if forward_handler is None or message.get("session_id") != runtime.session_id:
            raise AgentWsProtocolError("AGENT_WS_INVALID_CONTROL", "unbound task control")
        await forward_handler.handle_control(message)
        return current_seq

    if message_type == "ack":
        payload_raw = message.get("payload")
        payload = payload_raw if isinstance(payload_raw, dict) else {}
        acked_message_id = str(payload.get("acked_message_id") or "").strip()

        if acked_message_id and on_ack is not None:
            on_ack(acked_message_id)
        return current_seq

    if message_type == "error":
        payload_raw = message.get("payload")
        payload = payload_raw if isinstance(payload_raw, dict) else {}
        message_text = str(payload.get("message") or "").strip()

        code = str(payload.get("code") or "").strip()

        observe(
            "agent.ws.server_error",
            level="WARNING",
            code=code,
            message=message_text,
        )
        if code in _ABORT_ERROR_CODES:
            raise AgentWsProtocolError(code, message_text, action="abort")
        if code in _REFRESH_ERROR_CODES:
            raise AgentWsProtocolError(code, message_text, action="reconnect")
        if code in _REOPEN_ERROR_CODES:
            raise AgentWsProtocolError(code, message_text, action="reopen")
        return current_seq

    if message_type == "pong":
        return current_seq

    observe("agent.ws.unsupported", level="WARNING", message_type=message_type)
    return current_seq


@contextlib.asynccontextmanager
async def connection_scope(
    client: AgentClient,
    runtime: AgentSessionRuntime,
    *,
    on_disconnected: DisconnectedCallback | None = None
) -> typing.AsyncIterator[ClientConnection]:
    """消费当前握手令牌并管理单个 WS 连接及其断开通知。"""
    ws_token = runtime.ws_token
    if ws_token is None:
        raise RuntimeError("WebSocket handshake requires a refreshed token")
    runtime.ws_token = None
    try:
        connection = await client.connect_ws(
            session_id=runtime.session_id,
            ws_token=ws_token,
            ws_base_url=runtime.ws_url,
        )
        async with connection:
            yield connection
    finally:
        if on_disconnected is not None:
            on_disconnected()


async def connect_once(
    host: SubscriptionHost,
    client: AgentClient,
    runtime: AgentSessionRuntime,
    live_status: AgentLiveStatus,
    forward_handler: AgentForwardHandler | None = None,
    *,
    on_ready: ReadyCallback | None = None,
    on_connected: ConnectedCallback | None = None,
    on_disconnected: DisconnectedCallback | None = None,
    on_ack: AckCallback | None = None,
    ready_timeout_sec: float = AGENT_WS_READY_TIMEOUT_SEC
) -> None:
    """建立一次 WS 连接生命周期，并持续处理消息直到断开。"""
    connection_ready = asyncio.Event()

    def notify_ready() -> None:
        """记录当前连接已经完成握手并通知订阅运行时。"""
        if connection_ready.is_set():
            return None
        connection_ready.set()
        if on_ready is not None:
            on_ready()

    async with connection_scope(
        client,
        runtime,
        on_disconnected=on_disconnected,
    ) as connection:
        live_status.update(
            "Opening Long Link", "WebSocket connected, sending hello"
        )
        await client.send_hello(
            connection,
            session_id=runtime.session_id,
            device_id=runtime.device_id,
            client_version=runtime.client_version,
        )
        observe("agent.ws.hello_sent", session_id=runtime.session_id)

        await client.send_runtime_bind(
            connection,
            session_id=runtime.session_id,
            llm_conf=await build_runtime_llm_conf(host)
        )
        observe(
            "agent.ws.bound",
            session_id=runtime.session_id,
            ready_received=runtime.ready_received,
            last_acked_seq=runtime.last_acked_seq,
            resume_available=bool(runtime.resume_token),
        )
        if on_connected is not None:
            on_connected(client, connection, runtime, live_status)

        if runtime.resume_pending:
            live_status.update(
                "Resuming Session", f"Sending resume · seq={runtime.last_acked_seq}"
            )
            await client.send_resume(
                connection,
                session_id=runtime.session_id,
                last_acked_seq=runtime.last_acked_seq
            )
            observe(
                "agent.ws.resume.sent",
                session_id=runtime.session_id,
                last_acked_seq=runtime.last_acked_seq,
            )
        else:
            observe(
                "agent.ws.resume.skipped",
                session_id=runtime.session_id,
                reason="new_subscription",
            )

        ready_deadline = (
            asyncio.get_running_loop().time()
            + max(0.0, float(ready_timeout_sec))
        )

        while True:
            if ready_deadline is None:
                message = await recv_json_or_stop(
                    client,
                    connection,
                    host.lifecycle.stop_event,
                )
            else:
                ready_remaining = ready_deadline - asyncio.get_running_loop().time()
                if ready_remaining <= 0:
                    raise TimeoutError(
                        f"server did not send ready within {ready_timeout_sec:g}s"
                    )
                try:
                    message = await asyncio.wait_for(
                        recv_json_or_stop(
                            client,
                            connection,
                            host.lifecycle.stop_event,
                        ),
                        timeout=ready_remaining,
                    )
                except TimeoutError as error:
                    raise TimeoutError(
                        f"server did not send ready within {ready_timeout_sec:g}s"
                    ) from error

            payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}

            observe(
                "agent.ws.received",
                message_type=message.get("type"),
                seq=message.get("seq"),
                message_id=message.get("message_id"),
                call_id=payload.get("call_id"),
            )

            seq = extract_message_seq(message)
            if seq is not None and (runtime.resume_pending or seq != runtime.last_acked_seq + 1):
                raise AgentWsProtocolError("AGENT_WS_SEQUENCE_GAP", "live task outside the current window")
            handled_seq = await handle_server_message(
                host,
                client,
                connection,
                runtime,
                message,
                live_status,
                forward_handler,
                on_ready=notify_ready,
                on_ack=on_ack,
            )

            update_last_acked_seq(runtime, handled_seq)

            if connection_ready.is_set() and not runtime.resume_pending:
                ready_deadline = None


if __name__ == '__main__':
    pass
