# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""定义独立媒体连接的授权、双向事件和网络字节序帧。"""

import typing
from dataclasses import dataclass
from struct import Struct

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
)

HEADER = Struct("!4sBBHQQQQ")
MAX_VIDEO = 196608
MAX_AUDIO = 65536
Positive = typing.Annotated[int, Field(ge=1, lt=2**63)]
Count = typing.Annotated[int, Field(ge=0, lt=2**63)]
Identity = typing.Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")]


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", frozen=True, hide_input_in_errors=True)


class MediaCapabilities(_Record):
    """描述当前在线会话获准使用的模型与输入输出通道。"""

    session_id: Identity
    session_epoch: Positive
    provider: Identity
    endpoint_id: Identity
    model: Identity
    video_fps: int = Field(ge=1, le=30)
    audio_output: bool
    text_input: bool
    actions: bool


class MediaTicket(_Record):
    """接收可信控制面签发的一次性授权，不携带管理员凭据。"""

    ticket: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$", repr=False)
    expires_in: typing.Literal[30]
    path: typing.Literal["/v1/realtime/ws"]
    protocol: typing.Literal["duplex.v1"]
    capabilities: MediaCapabilities


class MediaReady(_Record):
    type: typing.Literal["session.ready"]
    generation: Identity
    protocol: typing.Literal["duplex.v1"]
    server_ms: Positive
    video_fps: int = Field(ge=1, le=30)
    video_codec: typing.Literal["jpeg"]
    video_ttl_ms: typing.Literal[2000]
    max_video_bytes: typing.Literal[196608]
    audio_codec: typing.Literal["pcm_s16le"]
    sample_rate: typing.Literal[24000]
    channels: typing.Literal[1]
    max_audio_bytes: typing.Literal[65536]
    idle_seconds: Positive
    lifetime_seconds: Positive


class InputAck(_Record):
    type: typing.Literal["input.ack"]
    generation: Identity
    channel: typing.Literal["control", "audio", "video"]
    seq: Positive
    revision: Count
    status: typing.Literal["accepted", "dropped", "coalesced", "forwarded", "interrupted", "pong"]
    observation_seq: Positive | None
    server_ms: Positive


class ResponseText(_Record):
    type: typing.Literal["response.text"]
    generation: Identity
    seq: Positive
    revision: Count
    response_seq: Positive
    text: str
    final: bool
    provisional: bool


class ActionProposal(_Record):
    type: typing.Literal["action.proposal"]
    generation: Identity
    action_seq: Positive
    observation_seq: Positive
    video_seq: Positive
    revision: Positive
    expires_ms: Positive
    action: dict[str, JsonValue]


class MediaFailure(_Record):
    type: typing.Literal["session.error"]
    generation: str
    code: Identity


class MediaClosed(_Record):
    type: typing.Literal["session.closed"]
    generation: Identity
    reason: Identity
    video_received: Count
    video_dropped: Count
    video_coalesced: Count
    video_missing: Count
    unknown_action: Positive | None
    unforwarded_receipt: Positive | None
    input_tokens: Count | None
    output_tokens: Count | None
    unknown_responses: Count | None


ServerEvent = InputAck | ResponseText | ActionProposal | MediaFailure | MediaClosed
EVENTS = TypeAdapter(typing.Annotated[ServerEvent, Field(discriminator="type")])


@dataclass(frozen=True, slots=True)
class ResponseAudio:
    """保留下行响应身份，空封存片不生成新的播放数据。"""

    seq: int
    sent_ms: int
    revision: int
    response_seq: int
    final: bool
    provisional: bool
    pcm: bytes


def unpack_audio(raw: bytes) -> ResponseAudio:
    """按已协商的采样格式校验下行头部并提取音频和封存信息。"""
    if len(raw) < HEADER.size or len(raw) > HEADER.size + MAX_AUDIO or len(raw) % 2:
        raise ValueError("invalid audio size")
    magic, channel, flags, reserved, seq, stamp, revision, response = HEADER.unpack_from(raw)
    if (magic != b"DPX1" or channel != 2 or reserved or flags > 3 or not seq or not stamp
            or not response or max(seq, stamp, revision, response) >= 2**63
            or (len(raw) == HEADER.size and not flags & 1)):
        raise ValueError("invalid audio frame")
    return ResponseAudio(seq, stamp, revision, response, bool(flags & 1), bool(flags & 2), raw[HEADER.size:])


if __name__ == '__main__':
    pass
