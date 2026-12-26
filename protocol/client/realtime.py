# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""在单次媒体租约内并发上传画面与语音、接收模型输出。"""

import asyncio
import json
import time
import typing
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from websockets.asyncio.client import (
    ClientConnection,
    connect,
)

from protocol.schema.realtime import (
    ActionProposal,
    EVENTS,
    HEADER,
    InputAck,
    MAX_AUDIO,
    MAX_VIDEO,
    MediaCapabilities,
    MediaClosed,
    MediaFailure,
    MediaReady,
    MediaTicket,
    ResponseAudio,
    ResponseText,
    ServerEvent,
    unpack_audio,
)
from protocol.transport.endpoints import service_endpoints


class _DirectConnection(connect):
    """固定票据兑换目标，不跟随重定向。"""

    def process_redirect(self, exc: Exception) -> Exception:
        """握手被重定向时直接终止，避免再次发送票据。"""
        return exc


def _endpoint(domain: str, path: str) -> str:
    """仅允许受信任 HTTPS 服务或本机隔离测试端口。"""
    url = urlsplit(domain)
    local = url.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not url.hostname or url.username is not None or url.query or url.fragment
            or not (url.scheme == "https" or (url.scheme == "http" and local))):
        raise ValueError("invalid realtime service origin")
    scheme = "wss" if url.scheme == "https" else "ws"
    return url._replace(scheme=scheme, path=url.path.rstrip("/") + path).geturl()


class RealtimeClient:
    """持有一条独立连接的代次、水位和未决提议，不代替宿主授权或执行动作。"""

    def __init__(self, socket: ClientConnection, ready: MediaReady, scope: MediaCapabilities) -> None:
        """按服务端时钟初始化媒体通道，所有计数仅属于本次连接。"""
        self.ready = ready
        self.scope = scope
        self._socket = socket
        self._origin = time.monotonic_ns()
        self._lock = asyncio.Lock()
        self._sent = {"control": 0, "audio": 0, "video": 0}
        self._acked = dict(self._sent)
        self._outputs: dict[str, tuple[int, int, int, bool, bool]] = {}
        self._revision = 0
        self._observation: tuple[int, int] | None = None
        self._intent_pending = 0
        self._last_action = 0
        self._proposal: ActionProposal | None = None
        self._closing = False
        self._closed = False

    def now_ms(self) -> int:
        """返回以握手为基准的采集时钟，调用方可在编码前记录。"""
        return self.ready.server_ms + (time.monotonic_ns() - self._origin) // 1_000_000

    async def _write(self, channel: str, seq: int, payload: bytes | str) -> int:
        """推进独立序列，写入结果不确定时终止连接并禁止重发。"""
        if self._closing:
            raise RuntimeError("media connection is closing")
        self._sent[channel] = seq
        try:
            async with asyncio.timeout(3):
                await self._socket.send(payload)
        except BaseException:
            self._closing = True
            raise
        return seq

    async def send_video(self, jpeg: bytes, *, captured_ms: int | None = None) -> int:
        """提交一张 JPEG，保留源画面采集时间。"""
        if (not isinstance(jpeg, bytes) or not jpeg.startswith(b"\xff\xd8\xff")
                or not jpeg.endswith(b"\xff\xd9") or len(jpeg) > MAX_VIDEO):
            raise ValueError("invalid video payload")
        return await self._media("video", 1, 0, jpeg, captured_ms)

    async def send_audio(
        self,
        pcm: bytes,
        *,
        final: bool = False,
        checkpoint: bool = False,
        captured_ms: int | None = None,
    ) -> int:
        """提交 24 kHz 单声道 PCM16，段内提交和末片不能同时指定。"""
        if (not isinstance(pcm, bytes) or not pcm or len(pcm) % 2 or len(pcm) > MAX_AUDIO
                or type(final) is not bool or type(checkpoint) is not bool or (final and checkpoint)):
            raise ValueError("invalid audio payload")
        return await self._media("audio", 2, int(final) | int(checkpoint) << 1, pcm, captured_ms)

    async def _media(self, key: str, channel: int, flags: int, data: bytes, captured_ms: int | None) -> int:
        """采集后再排队，等待发送锁期间不刷新画面时间。"""
        stamp = self.now_ms() if captured_ms is None else captured_ms
        if type(stamp) is not int or not 0 < stamp < 2**63:
            raise ValueError("invalid capture timestamp")
        async with self._lock:
            seq = self._sent[key] + 1
            header = HEADER.pack(b"DPX1", channel, flags, 0, seq, stamp, 0, 0)
            return await self._write(key, seq, header + data)

    async def _control(self, kind: str, **values: str | int) -> int:
        """串行提交同代次控制事件，关闭后只等待服务端终态。"""
        async with self._lock:
            seq = self._sent["control"] + 1
            event = {"type": kind, "generation": self.ready.generation, "seq": seq, **values}
            raw = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
            if len(raw.encode()) > 24576:
                raise ValueError("control message too large")
            if kind in {"input.interrupt", "input.text"}:
                self._intent_pending = seq
            await self._write("control", seq, raw)
            if kind == "session.close":
                self._closing = True
            return seq

    async def send_text(self, text: str) -> int:
        """只在模型明确开放文本上行时提交新意图。"""
        if not self.scope.text_input or not isinstance(text, str) or not 0 < len(text.encode()) <= 16384:
            raise ValueError("text input unavailable or invalid")
        return await self._control("input.text", text=text)

    async def interrupt(self) -> int:
        """请求撤销当前输出，不抹除已交付的动作身份。"""
        return await self._control("input.interrupt")

    async def ping(self) -> int:
        """仅维持媒体连接，控制面心跳由订阅客户端负责。"""
        return await self._control("session.ping")

    async def finish(self) -> int:
        """请求正常结束，调用方继续读取直至收到终态统计。"""
        return await self._control("session.close")

    def is_current(self, proposal: ActionProposal) -> bool:
        """在宿主授权执行前检查提议时效与观察身份，过期提议仍可报告实际结果。"""
        return (
            not self._closing and self.scope.actions
            and isinstance(proposal, ActionProposal) and self._proposal is proposal
            and self._intent_pending <= self._acked["control"]
            and self._observation == (proposal.video_seq, proposal.observation_seq)
            and self._revision == proposal.revision and self.now_ms() < proposal.expires_ms
        )

    async def send_result(
        self,
        proposal: ActionProposal,
        *,
        outcome: typing.Literal["completed", "failed", "unknown"],
        result: str,
    ) -> int:
        """仅为本连接交付的提议发送一次真实结果，未知结果不自动补偿。"""
        if self._proposal is not proposal or not self.scope.actions or not isinstance(proposal, ActionProposal):
            raise ValueError("unmatched action proposal")
        if outcome not in ("completed", "failed", "unknown") or not isinstance(result, str) or not 0 < len(result.encode()) <= 16384:
            raise ValueError("invalid action result")
        self._proposal = None
        try:
            return await self._control("action.result", action_seq=proposal.action_seq, revision=proposal.revision,
                                       observation_seq=proposal.observation_seq, outcome=outcome, result=result)
        except BaseException:
            self._closing = True
            raise

    def _output(self, event: ResponseText | ResponseAudio) -> None:
        """分通道验证响应分片顺序、版本及封存后的不可追加性。"""
        key = "audio" if isinstance(event, ResponseAudio) else "text"
        last = self._outputs.get(key)
        if last is None or event.response_seq > last[0]:
            if event.seq != 1:
                raise ValueError("missing first response fragment")
        elif (last[0] != event.response_seq or last[1] + 1 != event.seq or last[2] != event.revision
              or last[3] != event.provisional or last[4]):
            raise ValueError("invalid response sequence")
        if event.revision < self._revision:
            raise ValueError("superseded response")
        self._outputs[key] = (event.response_seq, event.seq, event.revision, event.provisional, event.final)

    async def receive(self) -> ServerEvent | ResponseAudio:
        """由单个读取者消费输出，拒绝跨代、重复回执和未授权提议。"""
        if self._closed:
            raise RuntimeError("media connection closed")
        try:
            return self._decode(await self._socket.recv())
        except Exception:
            self._closing = self._closed = True
            raise

    def _decode(self, raw: str | bytes) -> ServerEvent | ResponseAudio:
        """校验单个服务端消息，并仅在验证后推进通道状态。"""
        if isinstance(raw, bytes):
            if not self.scope.audio_output:
                raise ValueError("audio output not authorized")
            audio = unpack_audio(raw)
            self._output(audio)
            return audio
        event = EVENTS.validate_json(raw)
        if event.generation != self.ready.generation:
            raise ValueError("invalid media generation")
        if isinstance(event, InputAck):
            if not self._acked[event.channel] < event.seq <= self._sent[event.channel]:
                raise ValueError("invalid media acknowledgement")
            if event.channel == "video":
                if event.status == "accepted" and event.observation_seq is not None:
                    self._observation = (event.seq, event.observation_seq)
                elif event.status == "coalesced" and self._observation and self._observation[1] == event.observation_seq:
                    pass
                elif event.status != "dropped" or event.observation_seq is not None:
                    raise ValueError("invalid video acknowledgement")
            elif (event.observation_seq is not None
                  or event.channel == "audio" and event.status != "accepted"
                  or event.channel == "control" and event.status not in {"accepted", "pong", "interrupted", "forwarded"}):
                raise ValueError("invalid media acknowledgement status")
            self._acked[event.channel] = event.seq
            self._revision = max(self._revision, event.revision)
        elif isinstance(event, ResponseText):
            self._output(event)
        elif isinstance(event, ActionProposal):
            if (not self.scope.actions or self._proposal is not None or event.action_seq <= self._last_action
                    or event.video_seq > self._sent["video"] or event.revision < self._revision):
                raise ValueError("invalid action proposal")
            self._proposal = event
            self._last_action = event.action_seq
            self._revision = event.revision
        elif isinstance(event, MediaClosed):
            self._closing = self._closed = True
        elif isinstance(event, MediaFailure):
            self._closing = True
        return event


@asynccontextmanager
async def open_realtime(ticket: MediaTicket) -> typing.AsyncIterator[RealtimeClient]:
    """只向配置服务兑换一次短期票据，校验子协议和实际能力后交付连接。"""
    async with _DirectConnection(
        _endpoint(service_endpoints.domain(), ticket.path),
        additional_headers={"Authorization": "Bearer " + ticket.ticket},
        subprotocols=[ticket.protocol],
        open_timeout=15, close_timeout=3, max_size=524288, max_queue=8, compression=None, proxy=None,
    ) as socket:
        if socket.subprotocol != ticket.protocol:
            raise ValueError("media subprotocol not negotiated")
        async with asyncio.timeout(15):
            raw = await socket.recv()
        if not isinstance(raw, str):
            raise ValueError("expected media handshake")
        ready = MediaReady.model_validate_json(raw)
        if ready.video_fps != ticket.capabilities.video_fps:
            raise ValueError("media frame rate mismatch")
        client = RealtimeClient(socket, ready, ticket.capabilities)
        try:
            yield client
        finally:
            client._closing = client._closed = True


if __name__ == '__main__':
    pass
