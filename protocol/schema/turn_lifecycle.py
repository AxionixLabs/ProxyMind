# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import math
import re
import typing
from dataclasses import dataclass

from protocol.schema.json_value import JsonValue

TurnRuntimeStatus: typing.TypeAlias = typing.Literal[
    "queued",
    "running",
    "waiting_tool",
    "waiting_approval",
    "waiting_user",
    "reconciliation_required",
    "finalizing",
    "completed",
    "failed",
    "interrupted",
    "cancelled",
]

TurnCompletedStatus: typing.TypeAlias = typing.Literal[
    "completed",
    "failed",
    "interrupted",
    "cancelled",
]

_TURN_COMPLETED_REQUIRED_FIELDS: typing.Final[frozenset[str]] = frozenset({
    "type",
    "turn_id",
    "status",
    "error",
    "last_event_seq",
    "completed_at",
})
_TURN_COMPLETED_FIELDS: typing.Final[frozenset[str]] = (
    _TURN_COMPLETED_REQUIRED_FIELDS | {"duration_ms", "error_details"}
)


@dataclass(frozen=True, slots=True)
class TurnErrorDetails:
    """保存失败终态跨实时流、查询及重连共享的结构化分类。"""

    type: str
    source: str
    provider_code: str | None
    status_code: int | None
    retryable: bool

    def payload(self) -> dict[str, str | int | bool | None]:
        """重建终态快照中的公开错误字段。"""
        return {
            "type": self.type,
            "source": self.source,
            "provider_code": self.provider_code,
            "status_code": self.status_code,
            "retryable": self.retryable,
        }


def parse_turn_error_details(
    value: JsonValue, status: TurnCompletedStatus,
) -> TurnErrorDetails | None:
    """校验错误详情的归属、字段集合和取值范围。"""
    if value is None:
        return None
    if status != "failed" or not isinstance(value, dict) or set(value) != {
        "type", "source", "provider_code", "status_code", "retryable",
    }:
        raise ValueError("turn.completed error_details is invalid")
    category = value["type"]
    source = value["source"]
    code = value["provider_code"]
    http_status = value["status_code"]
    retryable = value["retryable"]
    if (
        not isinstance(category, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,127}", category)
        or not isinstance(source, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", source)
        or code is not None and (
            not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", code)
        )
        or http_status is not None and (
            isinstance(http_status, bool) or not isinstance(http_status, int) or not 100 <= http_status <= 599
        )
        or not isinstance(retryable, bool)
    ):
        raise ValueError("turn.completed error_details is invalid")
    return TurnErrorDetails(category, source, code, http_status, retryable)


@dataclass(frozen=True, slots=True)
class TurnCompletedSnapshot:
    """描述与唯一终态事件同构的持久化 wire 快照。"""
    type: typing.Literal["turn.completed"]
    turn_id: str
    status: TurnCompletedStatus
    error: str | None
    last_event_seq: int
    completed_at: float
    duration_ms: int | None = None
    error_details: TurnErrorDetails | None = None


def parse_turn_runtime_status(value: JsonValue) -> TurnRuntimeStatus:
    """读取服务端公开的 Durable Turn 运行状态。"""
    if value == "queued":
        return "queued"
    if value == "running":
        return "running"
    if value == "waiting_tool":
        return "waiting_tool"
    if value == "waiting_approval":
        return "waiting_approval"
    if value == "waiting_user":
        return "waiting_user"
    if value == "reconciliation_required":
        return "reconciliation_required"
    if value == "finalizing":
        return "finalizing"
    if value == "completed":
        return "completed"
    if value == "failed":
        return "failed"
    if value == "interrupted":
        return "interrupted"
    if value == "cancelled":
        return "cancelled"
    raise ValueError("turn runtime status is invalid")


def parse_turn_completed_status(value: JsonValue) -> TurnCompletedStatus:
    """读取服务端公开的唯一 Turn 终态。"""
    if value == "completed":
        return "completed"
    if value == "failed":
        return "failed"
    if value == "interrupted":
        return "interrupted"
    if value == "cancelled":
        return "cancelled"
    raise ValueError("turn completed status is invalid")


def is_terminal_turn_status(value: str) -> bool:
    """判断运行状态是否必须携带权威终态快照。"""
    return value in {"completed", "failed", "interrupted", "cancelled"}


def parse_turn_completed_snapshot(
    value: JsonValue,
    *,
    expected_turn_id: str,
    expected_status: str | None = None,
    expected_event_seq: int | None = None,
) -> TurnCompletedSnapshot | None:
    """严格校验并构建 `turn.completed` 的同构终态快照。"""
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or not _TURN_COMPLETED_REQUIRED_FIELDS.issubset(value)
        or not set(value).issubset(_TURN_COMPLETED_FIELDS)
    ):
        raise ValueError("turn completed snapshot is invalid")

    type_value = value.get("type")
    turn_id = value.get("turn_id")
    status_value = value.get("status")
    error = value.get("error")
    event_seq = value.get("last_event_seq")
    completed_at = value.get("completed_at")
    duration_ms = value.get("duration_ms")

    if (
        type_value != "turn.completed"
        or turn_id != expected_turn_id
        or not isinstance(status_value, str)
        or error is not None and not isinstance(error, str)
        or isinstance(event_seq, bool)
        or not isinstance(event_seq, int)
        or event_seq < 1
        or isinstance(completed_at, bool)
        or not isinstance(completed_at, (int, float))
        or not math.isfinite(float(completed_at))
        or float(completed_at) <= 0
        or duration_ms is not None and (
            isinstance(duration_ms, bool)
            or not isinstance(duration_ms, int)
            or duration_ms < 0
        )
    ):
        raise ValueError("turn completed snapshot is invalid")

    status = parse_turn_completed_status(status_value)
    if expected_status is not None and status != expected_status:
        raise ValueError("turn completed snapshot status does not match response")
    if expected_event_seq is not None and event_seq != expected_event_seq:
        raise ValueError("turn completed snapshot sequence does not match response")

    return TurnCompletedSnapshot(
        type="turn.completed",
        turn_id=expected_turn_id,
        status=status,
        error=error,
        last_event_seq=event_seq,
        completed_at=float(completed_at),
        duration_ms=duration_ms,
        error_details=parse_turn_error_details(value.get("error_details"), status),
    )


if __name__ == '__main__':
    pass
