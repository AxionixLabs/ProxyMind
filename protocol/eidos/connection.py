# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import itertools
import json
import typing
from pathlib import Path
from urllib.parse import urlsplit

from websockets.asyncio.client import (
    ClientConnection,
    connect,
)
from websockets.exceptions import (
    InvalidStatus,
    WebSocketException,
)

from protocol.schema.json_value import JsonObject
from protocol.eidos.errors import (
    EidosError,
    TransportClosedError,
    UnauthorizedError,
    rpc_error,
)

_CLOUD_WAIT_SECONDS = 90


class DirectConnection(connect):
    """禁止自动重定向，认证及会话只能绑定用户配置的端点。"""

    def process_redirect(self, exc: Exception) -> Exception:
        """始终保留原始握手错误。"""
        return exc


def _retry_delay(error: InvalidStatus) -> int:
    """读取网关给出的秒数，缺失或格式不合法时采用协议默认值。"""
    values = error.response.headers.get_all("Retry-After")
    if len(values) == 1:
        raw = values[0].strip()
        if raw.isascii() and raw.isdecimal():
            raw = raw.lstrip("0") or "0"
            return max(1, int(raw)) if len(raw) <= 3 else _CLOUD_WAIT_SECONDS
    return 2


class Connection:
    """一条连接只设一个读协程。响应按请求号匹配，反向请求不能阻塞收包。"""

    def __init__(
        self, incoming: typing.Callable[[str, JsonObject, int | str | None], None],
        disconnected: typing.Callable[[], None],
    ) -> None:
        """读协程只投递消息，业务侧拥有会话与审批状态。"""
        self.incoming = incoming
        self.disconnected = disconnected
        self.pending: dict[int, asyncio.Future[JsonObject]] = {}
        self.sequence = itertools.count(1)
        self.socket: ClientConnection | None = None
        self.process: asyncio.subprocess.Process | None = None
        self.reader: asyncio.Task[None] | None = None
        self.closed = False

    async def start(self, binary: str, overrides: tuple[str, ...], cwd: str | None, env: dict[str, str]) -> None:
        """使用宿主已核验的绝对路径启动本地子进程。"""
        if self.socket or self.process or self.closed or not Path(binary).is_absolute():
            raise EidosError("无效的本地内核入口或连接状态")
        args = [part for value in overrides for part in ("--config", value)]
        self.process = await asyncio.create_subprocess_exec(
            binary, *args, "--listen", "stdio://", cwd=cwd, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=64 * 1024 * 1024,
        )
        assert self.process.stdout is not None
        self.reader = asyncio.create_task(self._receive(self.process.stdout.readline), name="eidos-stdio")

    async def connect(
        self, url: str, token_provider: typing.Callable[[str | None], typing.Awaitable[str]], timeout: float,
    ) -> None:
        """仅在协议升级前等待云端就绪，所有尝试共用一个可取消的等待窗口。"""
        if self.closed or self.process or self.socket:
            raise EidosError("无效的内核连接状态")
        try:
            address = urlsplit(url)
            valid = (
                address.hostname and address.username is None and address.port != 0
                and not address.netloc.endswith(":") and "\\" not in address.netloc
                and url == f"wss://{address.netloc}/v1/eidos/ws"
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Invalid Cloud connection settings.")
        deadline = asyncio.get_running_loop().time() + _CLOUD_WAIT_SECONDS
        try:
            async with asyncio.timeout_at(deadline):
                self.socket = await self._handshake(url, token_provider, timeout, deadline)
        except TimeoutError:
            raise TransportClosedError("Cloud did not become ready in time. Please retry.") from None
        self.reader = asyncio.create_task(self._receive(self.socket.recv), name="eidos-ws")

    async def _handshake(
        self, url: str, token_provider: typing.Callable[[str | None], typing.Awaitable[str]], timeout: float, deadline: float,
    ) -> ClientConnection:
        """只重试临时连接故障和服务未就绪，整次握手最多因拒绝换票一次。"""
        rejected = None
        refreshed = False
        while True:
            token = await token_provider(rejected)
            rejected = None
            if not token:
                raise UnauthorizedError("Sign in to Cloud with /env.")
            if not token.isascii() or not token.isprintable() or " " in token:
                raise ValueError("内核访问令牌无效")
            try:
                return await DirectConnection(
                    url, additional_headers={"Authorization": f"Bearer {token}"},
                    proxy=None, compression=None, open_timeout=timeout, close_timeout=2, max_size=64 * 1024 * 1024,
                )
            except InvalidStatus as error:
                if error.response.status_code == 401:
                    if refreshed:
                        raise UnauthorizedError("Cloud sign-in expired. Sign in again with /env.") from None
                    refreshed = True
                    rejected = token
                    continue
                if error.response.status_code != 503:
                    raise TransportClosedError("Cloud connection rejected.") from None
                delay = _retry_delay(error)
            except (ConnectionError, TimeoutError):
                delay = 2
            except (OSError, WebSocketException, ValueError):
                raise TransportClosedError("无法连接指定的执行内核") from None
            if asyncio.get_running_loop().time() + delay >= deadline:
                raise TransportClosedError("Cloud did not become ready in time. Please retry.")
            await asyncio.sleep(delay)

    async def send(self, message: JsonObject) -> None:
        """将一帧完整写入缓冲区，再等待背压解除。"""
        if self.closed:
            raise TransportClosedError("内核连接已关闭")
        try:
            frame = json.dumps(message, ensure_ascii=False, allow_nan=False)
            if self.socket:
                await self.socket.send(frame)
                return
            if not self.process or not self.process.stdin:
                raise TransportClosedError("内核连接尚未建立")
            self.process.stdin.write(frame.encode() + b"\n")
            await self.process.stdin.drain()
        except (OSError, RuntimeError, WebSocketException) as exc:
            self._fail("内核写入中断")
            raise TransportClosedError("内核写入中断") from exc

    async def request(self, method: str, params: JsonObject, timeout: float) -> JsonObject:
        """超时后解除等待，迟到响应不能交给新请求。"""
        rid = next(self.sequence)
        future: asyncio.Future[JsonObject] = asyncio.get_running_loop().create_future()
        self.pending[rid] = future
        try:
            async with asyncio.timeout(timeout):
                await self.send({"id": rid, "method": method, "params": params})
                return await future
        finally:
            self.pending.pop(rid, None)
            if future.done() and not future.cancelled():
                future.exception()

    async def _receive(self, receive: typing.Callable[[], typing.Awaitable[bytes | str]]) -> None:
        """非法消息使连接整体失效，避免将格式错误当成成功。"""
        reason = "内核连接意外结束"
        try:
            while line := await receive():
                data = json.loads(line)
                if not isinstance(data, dict):
                    raise ValueError("frame")
                self._dispatch(data)
        except (ValueError, TypeError, EidosError, OSError, WebSocketException, asyncio.QueueFull) as exc:
            reason = f"内核通信失败 ({type(exc).__name__})"
        finally:
            self._fail(reason)

    def _dispatch(self, frame: JsonObject) -> None:
        """服务端反向调用的编号空间与本地请求独立。"""
        rid = frame.get("id")
        if "id" in frame and type(rid) not in (str, int):
            raise ValueError("request id")
        if "method" in frame:
            method, params = frame["method"], frame.get("params", {})
            if not isinstance(method, str) or not isinstance(params, dict):
                raise ValueError("method")
            self.incoming(method, params, rid if isinstance(rid, (str, int)) else None)
            return
        if not isinstance(rid, int) or ("result" in frame) == ("error" in frame):
            raise ValueError("response")
        future = self.pending.get(rid)
        if not future or future.done():
            return
        error, result = frame.get("error"), frame.get("result")
        if isinstance(error, dict):
            code, message = error.get("code"), error.get("message")
            if isinstance(code, int) and isinstance(message, str):
                future.set_exception(rpc_error(code, message))
                return
        elif isinstance(result, dict):
            future.set_result(result)
            return
        raise ValueError("invalid response")

    def _fail(self, reason: str) -> None:
        """完成所有等待并通知上层撤销交互。"""
        if self.closed:
            return
        self.closed = True
        for future in self.pending.values():
            if not future.done():
                future.set_exception(TransportClosedError(reason))
        self.disconnected()

    async def close(self) -> None:
        """先关闭输入让内核正常退出，超时后回收本连接启动的进程。"""
        self._fail("内核连接已关闭")
        if self.socket:
            await self.socket.close()
        proc = self.process
        if proc:
            if proc.stdin:
                proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 3)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        if self.reader:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)


if __name__ == '__main__':
    pass
