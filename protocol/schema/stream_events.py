# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import copy
import typing
from dataclasses import (
    dataclass,
    field,
)

TurnCompletedStatus: typing.TypeAlias = typing.Literal["completed", "failed", "interrupted", "cancelled"]

EffectReplay: typing.TypeAlias = typing.Literal[
    "safe",
    "manual"
]

ContextCompactionPhase: typing.TypeAlias = typing.Literal[
    "pre_turn",
    "mid_turn",
    "standalone",
]

ContextCompactionTrigger: typing.TypeAlias = typing.Literal[
    "automatic",
    "manual",
]


@dataclass(frozen=True, slots=True)
class ExecutionEffect:
    """描述客户端执行前必须遵守的持久效果约束。"""
    effect_id: str
    fingerprint: str
    replay: EffectReplay


@dataclass(frozen=True, slots=True, kw_only=True)
class StreamEvent:
    """描述流式协议事件的公共字段。"""
    type: str
    proto: str = ""
    cid: str = ""
    sid: str = ""
    turn_id: str = ""
    event_seq: int | None = None
    round: int | None = None
    presentation_epoch: int = 1
    display: dict[str, typing.Any] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ItemStreamEvent(StreamEvent):
    """描述带有稳定 Canonical Item 投影的可展示事件。"""
    item_id: str = ""
    item_kind: typing.Literal["context_compaction"] = "context_compaction"
    item_status: typing.Literal["registered", "in_progress", "completed", "failed"] = "registered"


@dataclass(frozen=True, slots=True, kw_only=True)
class MarkerEvent(StreamEvent):
    """描述不携带业务载荷的流式标记。"""


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnTerminalEvent(StreamEvent):
    """描述模型轮次终态携带的响应元数据。"""
    response_id: str = ""
    model: str = ""
    route: str = ""
    request_id: str = ""
    service_tier: str = ""
    usage: dict[str, typing.Any] = field(default_factory=dict)
    stop_reason: str | None = None
    stop_sequence: str | None = None

    def __post_init__(self) -> None:
        """复制用量数据，避免外部引用修改不可变事件。"""
        object.__setattr__(self, "usage", copy.deepcopy(dict(self.usage or {})))


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnCompletedEvent(TurnTerminalEvent):
    """传递已确认的轮次终态。"""
    status: TurnCompletedStatus
    last_event_seq: int
    completed_at: float
    duration_ms: int | None = None
    error: str = ""
    error_type: str = ""
    error_source: str = ""
    provider_code: str | None = None
    status_code: int | None = None
    retryable: bool | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnInputAcceptedEvent(StreamEvent):
    """描述已写入当前逻辑轮次的引导输入。"""
    client_message_id: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnInputDiscardedEvent(StreamEvent):
    """标记内核已接收排队、在中断时确认未写入该轮次的输入。"""
    client_message_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionTitleUpdatedEvent(StreamEvent):
    """传递会话标题更新。"""
    title: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextCompactionEvent(ItemStreamEvent):
    """描述内核确认的上下文压缩过程。"""
    phase: ContextCompactionPhase
    trigger: ContextCompactionTrigger
    reason: str
    error_type: str | None = None
    retryable: bool | None = None
    before_items: int | None = None
    after_items: int | None = None
    before_chars: int | None = None
    after_chars: int | None = None
    dropped_items: int | None = None
    reduction_ratio: float | None = None
    latency_ms: int | None = None
    replacement_version: int | None = None


if __name__ == '__main__':
    pass
