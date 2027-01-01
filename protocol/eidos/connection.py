# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import itertools
import json
import typing
from pathlib import Path

from protocol.schema.json_value import JsonObject
from protocol.eidos.errors import (
    EidosError,
    TransportClosedError,
    rpc_error,
)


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
        self.process: asyncio.subprocess.Process | None = None
        self.reader: asyncio.Task[None] | None = None
        self.closed = False

    async def start(self, binary: str, overrides: tuple[str, ...], cwd: str | None, env: dict[str, str]) -> None:
        """使用宿主已核验的绝对路径启动本地子进程。"""
        if self.process or self.closed or not Path(binary).is_absolute():
            raise EidosError("无效的本地内核入口或连接状态")
        args = [part for value in overrides for part in ("--config", value)]
        self.process = await asyncio.create_subprocess_exec(
            binary, *args, "--listen", "stdio://", cwd=cwd, env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=64 * 1024 * 1024,
        )
        assert self.process.stdout is not None
        self.reader = asyncio.create_task(self._receive(self.process.stdout.readline), name="eidos-stdio")

    async def send(self, message: JsonObject) -> None:
        """将一帧完整写入缓冲区，再等待背压解除。"""
        if self.closed:
            raise TransportClosedError("内核连接已关闭")
        try:
            frame = json.dumps(message, ensure_ascii=False, allow_nan=False)
            if not self.process or not self.process.stdin:
                raise TransportClosedError("内核连接尚未建立")
            self.process.stdin.write(frame.encode() + b"\n")
            await self.process.stdin.drain()
        except (OSError, RuntimeError) as exc:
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
        cause: BaseException | None = None
        try:
            while line := await receive():
                data = json.loads(line)
                if not isinstance(data, dict):
                    raise ValueError("frame")
                self._dispatch(data)
        except (ValueError, TypeError, EidosError, OSError, asyncio.QueueFull) as exc:
            reason = "内核通信失败"
            cause = exc
        finally:
            self._fail(reason, cause)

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

    def _fail(self, reason: str, cause: BaseException | None = None) -> None:
        """完成所有等待并通知上层撤销交互。"""
        if self.closed:
            return
        self.closed = True
        for future in self.pending.values():
            if not future.done():
                failure = TransportClosedError(reason)
                failure.__cause__ = cause
                future.set_exception(failure)
        self.disconnected()

    async def close(self) -> None:
        """先关闭输入让内核正常退出，超时后回收本连接启动的进程。"""
        self._fail("内核连接已关闭")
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
