# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import ipaddress
import shutil
import socket
import typing

import anyio
import httpx

from anyio.abc import ObjectReceiveStream
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from mcp.client.session_group import (
    SseServerParameters,
    StreamableHttpParameters,
)
from mcp.client.stdio import StdioServerParameters
from mcp.shared.message import SessionMessage

from .settings import (
    DEFAULT_MCP_REQ_TIMEOUT_SEC,
    DEFAULT_MCP_SSE_TIMEOUT_SEC,
    positive_float,
    request_timeout_sec,
    string_list,
    string_map,
)


class ObservedMcpReadStream(ObjectReceiveStream[SessionMessage | Exception]):
    """包装 SDK 的公开接收流，将已观察到的 EOF 交还连接 owner；不主动发起探测。"""

    def __init__(
        self, stream: ObjectReceiveStream[SessionMessage | Exception], disconnected: asyncio.Event,
    ) -> None:
        """绑定传输流和所属连接的断开信号。"""
        self._stream = stream
        self._disconnected = disconnected

    async def receive(self) -> SessionMessage | Exception:
        """转交消息，在远端关闭或底层流失效时通知 owner。"""
        try:
            message = await self._stream.receive()
            if isinstance(message, Exception):
                self._disconnected.set()
            return message
        except (anyio.EndOfStream, anyio.ClosedResourceError, anyio.BrokenResourceError):
            self._disconnected.set()
            raise

    async def aclose(self) -> None:
        """释放包装的流，连接栈仍由进入它的任务关闭。"""
        await self._stream.aclose()


class _ObservedHttpStream(httpx.AsyncByteStream):
    """观察已发起请求的响应流，不通过额外请求探测连接。"""

    def __init__(self, stream: httpx.AsyncByteStream, disconnected: asyncio.Event, *, watch_eof: bool) -> None:
        """绑定响应流，只有常驻 GET 事件流的正常 EOF 才代表断线。"""
        self._stream = stream
        self._disconnected = disconnected
        self._watch_eof = watch_eof

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """转发字节，在传输失败时立即唤醒 MCP owner。"""
        try:
            async for chunk in self._stream:
                yield chunk
        except httpx.TransportError:
            self._disconnected.set()
            raise
        else:
            if self._watch_eof:
                self._disconnected.set()

    async def aclose(self) -> None:
        """释放原始响应流。"""
        await self._stream.aclose()


class _ObservedHttpTransport(httpx.AsyncBaseTransport):
    """把 SDK 隐藏的 HTTP 断线交给 owner，并阻止失效连接上的后续自动请求。"""

    def __init__(self, disconnected: asyncio.Event) -> None:
        """为单连接持有独立 HTTP transport。"""
        self._transport = httpx.AsyncHTTPTransport(trust_env=False)
        self._disconnected = disconnected

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """执行原请求并包装响应，关闭 DELETE 仍可完成 SDK 会话释放。"""
        if self._disconnected.is_set() and request.method != "DELETE":
            raise httpx.ReadError("MCP transport is disconnected", request=request)
        try:
            response = await self._transport.handle_async_request(request)
        except httpx.TransportError:
            self._disconnected.set()
            raise
        stream = response.stream
        if not isinstance(stream, httpx.AsyncByteStream):
            raise TypeError("MCP HTTP transport requires an asynchronous response stream")
        response.stream = _ObservedHttpStream(
            stream, self._disconnected,
            watch_eof=(request.method == "GET" and response.status_code == 200
                       and response.headers.get("content-type", "").startswith("text/event-stream")),
        )
        return response

    async def aclose(self) -> None:
        """由创建客户端的连接栈回收 HTTP transport。"""
        await self._transport.aclose()


async def _validate_http_redirect(response: httpx.Response) -> None:
    """在 HTTPX 发起下一跳前校验来源，拒绝目标时不回显服务器提供的地址。"""
    if not response.has_redirect_location:
        return
    original = response.request.url
    try:
        target = original.join(response.headers["location"])
    except httpx.InvalidURL:
        raise httpx.RemoteProtocolError("MCP HTTP redirect target is invalid") from None
    if target.userinfo or (original.scheme, original.host, original.port) != (
        target.scheme, target.host, target.port,
    ):
        raise httpx.RemoteProtocolError("MCP HTTP redirect to a different origin is not allowed")
    if target.scheme == "http" and target.host != "localhost":
        try:
            ipaddress.ip_address(target.host)
        except ValueError:
            raise httpx.RemoteProtocolError("MCP HTTP redirects for hostnames require HTTPS") from None


def external_http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx.Timeout | None = None,
    auth: httpx.Auth | None = None,
    *,
    disconnected: asyncio.Event | None = None,
) -> httpx.AsyncClient:
    """创建外部 HTTP/SSE MCP 服务使用的 HTTP 客户端。"""
    return httpx.AsyncClient(
        headers=headers,
        auth=auth,
        follow_redirects=auth is None,
        max_redirects=10,
        event_hooks={"response": [_validate_http_redirect]} if auth is None else None,
        timeout=timeout or httpx.Timeout(
            DEFAULT_MCP_REQ_TIMEOUT_SEC,
            read=DEFAULT_MCP_SSE_TIMEOUT_SEC,
        ),
        trust_env=False,
        transport=_ObservedHttpTransport(disconnected) if disconnected is not None else None,
    )


def _encoding_error_handler(
    value: typing.Any,
) -> typing.Literal["strict", "ignore", "replace"]:
    """校验并返回 SDK 支持的文本解码错误策略。"""
    normalized = str(value or "strict").strip().lower()
    if normalized == "ignore":
        return "ignore"
    if normalized == "replace":
        return "replace"
    return "strict"


def build_server_params(server: dict[str, typing.Any]) -> StdioServerParameters | SseServerParameters | StreamableHttpParameters:
    """按 transport 类型构造 MCP SDK 所需的服务参数对象。"""
    transport = str(
        server.get("transport") or "streamable_http"
    ).strip().lower()
    timeout_sec = request_timeout_sec(server)

    if transport == "stdio":
        command = str(server.get("command") or "").strip()
        if not command:
            raise ValueError("stdio MCP server missing command")
        cwd = str(server.get("cwd") or "").strip() or None
        return StdioServerParameters(
            command=command,
            args=string_list(server.get("args")),
            env=string_map(server.get("env")) or None,
            cwd=cwd,
            encoding=str(
                server.get("encoding") or "utf-8"
            ).strip() or "utf-8",
            encoding_error_handler=_encoding_error_handler(
                server.get("encoding_error_handler")
            ),
        )

    sse_read_timeout_sec = positive_float(
        server.get("sse_read_timeout_sec"),
        DEFAULT_MCP_SSE_TIMEOUT_SEC,
    )
    url = str(server.get("url") or "").strip()

    if transport == "sse":
        if not url:
            raise ValueError("sse MCP server missing url")
        return SseServerParameters(
            url=url,
            headers=dict(server.get("headers") or {}) or None,
            timeout=timeout_sec,
            sse_read_timeout=sse_read_timeout_sec,
        )

    if not url:
        raise ValueError("streamable_http MCP server missing url")
    return StreamableHttpParameters(
        url=url,
        headers=dict(server.get("headers") or {}) or None,
        timeout=timedelta(seconds=timeout_sec),
        sse_read_timeout=timedelta(seconds=sse_read_timeout_sec),
        terminate_on_close=bool(server.get("terminate_on_close", True)),
    )


async def preflight_server(server: dict[str, typing.Any]) -> None:
    """对外部 MCP 服务执行连接前检查。"""
    if str(server.get("transport") or "").strip().lower() == "stdio":
        await asyncio.to_thread(preflight_stdio_server, server)
        return None

    url = str(server.get("url") or "").strip()
    parsed = urlsplit(url)
    host = parsed.hostname
    if not host:
        raise ValueError("MCP server missing host")

    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    timeout_sec = min(positive_float(server.get("timeout_sec"), 30.0), 1.0)
    errors: list[str] = []

    try:
        targets = await preflight_targets(host, port)
    except OSError as error:
        raise RuntimeError(
            f"endpoint unavailable {host}:{port} "
            f"({type(error).__name__}: {error})"
        ) from error

    if not targets:
        raise RuntimeError(
            f"endpoint unavailable {host}:{port} (no resolved address)"
        )

    tasks = {
        asyncio.create_task(
            probe_preflight_target(target, timeout_sec)
        ): target
        for target in targets
    }
    pending = set(tasks)

    try:
        while pending:
            done, pending = await asyncio.wait(
                pending,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                _, address, target_port = tasks[task]
                try:
                    await task
                    return None
                except BaseException as error:
                    errors.append(
                        f"{address}:{target_port} "
                        f"{type(error).__name__}: {error}"
                    )
    finally:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    raise RuntimeError(
        f"endpoint unavailable {host}:{port} ({'; '.join(errors)})"
    )


def preflight_stdio_server(server: dict[str, typing.Any]) -> None:
    """对 stdio MCP 服务执行不启动进程的静态检查。"""
    command = str(server.get("command") or "").strip()
    if not command:
        raise ValueError("stdio MCP server missing command")

    cwd = str(server.get("cwd") or "").strip()
    if cwd and not Path(cwd).expanduser().is_dir():
        raise RuntimeError(f"stdio cwd unavailable: {cwd}")

    command_path = Path(command).expanduser()
    if command_path.parent != Path(".") or command_path.is_absolute():
        if not command_path.exists():
            raise RuntimeError(f"stdio command unavailable: {command}")
        if command_path.is_dir():
            raise RuntimeError(f"stdio command is a directory: {command}")
        return None

    if shutil.which(command) is None:
        raise RuntimeError(f"stdio command unavailable: {command}")
    return None


async def preflight_targets(
    host: str,
    port: int,
) -> list[tuple[socket.AddressFamily, str, int]]:
    """解析主机端口对应的预检连接目标。"""
    targets: list[tuple[socket.AddressFamily, str, int]] = []
    seen: set[tuple[socket.AddressFamily, str, int]] = set()
    infos = await asyncio.get_running_loop().getaddrinfo(
        host,
        port,
        type=socket.SOCK_STREAM,
    )

    for family, _, _, _, sockaddr in infos:
        address = str(sockaddr[0])
        target_port = int(sockaddr[1])
        key = (family, address, target_port)
        if key in seen:
            continue
        seen.add(key)
        targets.append(key)

    targets.sort(key=lambda item: 0 if item[0] == socket.AF_INET else 1)
    return targets


async def probe_preflight_target(
    target: tuple[socket.AddressFamily, str, int],
    timeout_sec: float,
) -> None:
    """尝试连接单个地址目标，用于判断远端端口可达性。"""
    family, address, target_port = target
    writer: asyncio.StreamWriter | None = None

    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(
                address,
                target_port,
                family=family,
            ),
            timeout=timeout_sec,
        )
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


if __name__ == '__main__':
    pass
