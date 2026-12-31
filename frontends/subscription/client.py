# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import json
import os
import socket
import ssl
import typing
from urllib.parse import (
    urlencode,
    urlsplit,
)

import certifi
import httpx
import websockets
from websockets.asyncio.client import ClientConnection

from metadata import const
from protocol.schema.subscription import (
    AgentOpenData,
    AgentOpenResponse,
    AgentResumeData,
    AgentResumeResponse,
)
from protocol.transport import config
from protocol.transport.auth import build_service_headers
from .wire import (
    build_envelope,
    ensure_ws_base
)


class AgentClient(object):
    """`/v1/agents` 协议使用的 HTTP + WS 订阅客户端。"""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_sec: float = 15.0
    ) -> None:
        """初始化订阅客户端的基础地址和超时时间。"""
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec

    def _validate_origins(self, data: AgentOpenData | AgentResumeData) -> None:
        """只向当前服务源交付握手令牌，网页入口同样限制在该服务源。"""
        base = urlsplit(self.base_url)
        web = urlsplit(data.web_url)
        ws = urlsplit(data.ws_url)
        expected = "wss" if base.scheme == "https" else "ws"
        if (web.scheme != base.scheme or ws.scheme != expected
                or web.netloc != base.netloc or ws.netloc != base.netloc):
            raise ValueError("subscription response origin mismatch")

    @staticmethod
    def _certifi_path() -> str:
        """返回当前运行时 `certifi` 解析出的 CA bundle 路径。"""
        return certifi.where()

    @staticmethod
    def _build_ssl_context(cafile: str) -> ssl.SSLContext:
        """构建显式绑定 `certifi` 证书包的 SSL context。"""
        return ssl.create_default_context(cafile=cafile)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: typing.Any = None,
    ) -> dict[str, typing.Any]:
        """使用仅限订阅端的令牌发起 HTTP 请求，并统一返回 JSON 响应。"""
        timeout = httpx.Timeout(
            connect=self.timeout_sec,
            read=max(30.0, self.timeout_sec),
            write=self.timeout_sec,
            pool=self.timeout_sec,
        )

        token_value = config.agent_client_token()
        signature = build_service_headers() if os.getenv("RUNTIME_SERVICE_SECRET", "").strip() else {}

        verify: str | bool = True
        if self.base_url.startswith("https://"):
            cafile = self._certifi_path()
            verify = cafile

        async with httpx.AsyncClient(timeout=timeout, verify=verify) as http:
            response = await http.request(
                method=method,
                url=f"{self.base_url}{path}",
                headers={
                    **signature,
                    "X-Agent-Token": token_value,
                    "Content-Type": "application/json",
                },
                json=json_body,
            )

        response.raise_for_status()

        if not response.content:
            return {}

        body = response.json()
        if not isinstance(body, dict):
            raise ValueError("subscription response must be a JSON object")
        return body

    async def open_session(
        self,
        *,
        device_id: str,
        agent_id: str,
        client_version: str,
        platform: str,
        arch: str,
        hostname: str | None = None,
    ) -> AgentOpenData:
        """调用 `/v1/agents/open` 创建新的订阅会话。"""
        payload = {
            "device_id": device_id,
            "agent_id": agent_id,
            "client_version": client_version,
            "platform": platform,
            "arch": arch,
            "hostname": hostname or socket.gethostname(),
        }
        response = await self._request(method="POST", path="/v1/agents/open", json_body=payload)
        data = AgentOpenResponse.model_validate(response).data
        self._validate_origins(data)
        if data.session.device_id != device_id or data.session.agent_id != agent_id:
            raise ValueError("subscription identity mismatch")
        return data

    async def resume_session(
        self,
        *,
        session_id: str,
        resume_token: str,
        last_acked_seq: int,
    ) -> AgentResumeData:
        """用会话身份和已确认水位续订，禁止切换到其他会话。"""
        response = await self._request(
            method="POST", path="/v1/agents/resume",
            json_body={"session_id": session_id, "resume_token": resume_token, "last_acked_seq": last_acked_seq},
        )
        data = AgentResumeResponse.model_validate(response).data
        self._validate_origins(data)
        if data.session_id != session_id:
            raise ValueError("resumed session identity mismatch")
        return data

    def build_ws_url(self, *, session_id: str, ws_token: str, ws_base_url: str | None = None) -> str:
        """拼出 `/v1/agents/ws` 连接地址，并处理 HTTP/WS 协议前缀转换。"""
        query = urlencode({"session_id": session_id, "ws_token": ws_token})
        source = (ws_base_url or self.base_url).rstrip("/")

        if source.startswith("ws://") or source.startswith("wss://"):
            if self.base_url.startswith("https://") and source.startswith("ws://"):
                source = "wss://" + source[len("ws://"):]
        else:
            source = ensure_ws_base(source)

        if source.endswith("/v1/agents/ws"):
            return f"{source}?{query}"

        return f"{source}/v1/agents/ws?{query}"

    async def connect_ws(
        self,
        *,
        session_id: str,
        ws_token: str,
        ws_base_url: str | None = None
    ) -> ClientConnection:
        """建立订阅协议的 WebSocket 连接。"""
        url = self.build_ws_url(
            session_id=session_id,
            ws_token=ws_token,
            ws_base_url=ws_base_url
        )
        connect_kwargs: dict[str, typing.Any] = {
            "open_timeout": self.timeout_sec,
            "close_timeout": 1.0,
            "max_size": 32 * 1024 * 1024,
            "ping_interval": None
        }

        if url.startswith("wss://"):
            cafile = self._certifi_path()
            connect_kwargs["ssl"] = self._build_ssl_context(cafile)

        return await websockets.connect(url, **connect_kwargs)

    @staticmethod
    async def send_json(connection: ClientConnection, envelope: dict[str, typing.Any]) -> None:
        """把协议信封编码成 JSON 并发送到当前连接。"""
        await connection.send(json.dumps(envelope, ensure_ascii=False))

    @staticmethod
    async def recv_json(connection: ClientConnection) -> dict[str, typing.Any]:
        """从当前连接接收一条 JSON 消息，并按项目字符集解码。"""
        raw = await connection.recv()
        if isinstance(raw, bytes):
            raw = raw.decode(const.CHARSET)
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError("subscription message must be a JSON object")
        return value

    async def send_hello(
        self,
        connection: ClientConnection,
        *,
        session_id: str,
        device_id: str,
        client_version: str
    ) -> None:
        """发送首次握手用的 `hello` 消息。"""
        await self.send_json(
            connection,
            build_envelope(
                message_type="hello",
                session_id=session_id,
                payload={
                    "client_version": client_version,
                    "device_id": device_id
                }
            )
        )

    async def send_resume(
        self,
        connection: ClientConnection,
        *,
        session_id: str,
        last_acked_seq: int
    ) -> None:
        """发送 `resume` 消息，告知服务端本地已确认到的序号。"""
        await self.send_json(
            connection,
            build_envelope(
                message_type="resume",
                session_id=session_id,
                payload={"last_acked_seq": last_acked_seq}
            )
        )

    async def send_pong(self, connection: ClientConnection, *, session_id: str) -> None:
        """回复服务端 `ping`，维持连接心跳。"""
        await self.send_json(connection, build_envelope("pong", session_id))

    async def send_task_received(
        self,
        connection: ClientConnection,
        *,
        session_id: str,
        cid: str,
        sid: str,
        call_id: str,
        acked_message_id: str,
        disposition: typing.Literal["queued", "auto_run"]
    ) -> None:
        """发送 `task.received`，确认已收到指定 `task.dispatch`。"""
        await self.send_json(
            connection,
            build_envelope(
                message_type="task.received",
                session_id=session_id,
                cid=cid,
                sid=sid,
                payload={
                    "call_id": call_id,
                    "acked_message_id": acked_message_id,
                    "disposition": disposition
                }
            )
        )

    async def send_task_started(
        self,
        connection: ClientConnection,
        *,
        session_id: str,
        cid: str,
        sid: str,
        call_id: str
    ) -> None:
        """发送 `task.started`，告知服务端本地已开始执行任务。"""
        await self.send_json(
            connection,
            build_envelope(
                message_type="task.started",
                session_id=session_id,
                cid=cid,
                sid=sid,
                payload={"call_id": call_id}
            )
        )

    async def send_task_completed(
        self,
        connection: ClientConnection,
        *,
        session_id: str,
        cid: str,
        sid: str,
        call_id: str,
        result: str,
    ) -> None:
        """发送 `task.completed`，告知服务端本地已完成任务。"""
        await self.send_json(
            connection,
            build_envelope(
                message_type="task.completed",
                session_id=session_id,
                cid=cid,
                sid=sid,
                payload={"call_id": call_id, "result": result}
            )
        )

    async def send_task_failed(
        self,
        connection: ClientConnection,
        *,
        session_id: str,
        cid: str,
        sid: str,
        call_id: str,
        error_type: str,
        error_message: str
    ) -> None:
        """发送 `task.failed`，告知服务端本地任务失败。"""
        await self.send_json(
            connection,
            build_envelope(
                message_type="task.failed",
                session_id=session_id,
                cid=cid,
                sid=sid,
                payload={
                    "call_id": call_id,
                    "error": {
                        "type": error_type,
                        "message": error_message
                    }
                }
            )
        )

    async def send_task_cancelled(
        self,
        connection: ClientConnection,
        *,
        session_id: str,
        cid: str,
        sid: str,
        call_id: str,
        reason: typing.Literal[
            "user_interrupted",
            "message_deleted",
            "client_shutdown"
        ]
    ) -> None:
        """发送 `task.cancelled`，告知服务端任务已被本地取消。"""
        await self.send_json(
            connection,
            build_envelope(
                message_type="task.cancelled",
                session_id=session_id,
                cid=cid,
                sid=sid,
                payload={
                    "call_id": call_id,
                    "reason": reason
                }
            )
        )


if __name__ == '__main__':
    pass
