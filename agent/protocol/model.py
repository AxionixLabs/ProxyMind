# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Mapping
from dataclasses import dataclass

from .json_value import (
    JsonValue,
    ThawedJsonValue,
    freeze_json,
    thaw_json,
)

ModelStreamEndReason: typing.TypeAlias = typing.Literal[
    "settled",
    "fatal",
    "cancelled",
    "protocol_error",
]


@dataclass(frozen=True, slots=True)
class ReviewIntent:
    """保存本地审查的目标、轮次坐标和会话模式。"""

    cid: str
    sid: str
    turn_id: str
    target: Mapping[str, JsonValue]
    session_mode: typing.Literal["create", "existing"]

    def __post_init__(self) -> None:
        """校验本地身份并冻结审查目标。"""
        for field_name in ("cid", "sid", "turn_id"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"review {field_name} is required")
            object.__setattr__(self, field_name, value.strip())
        if self.session_mode not in {"create", "existing"}:
            raise ValueError("review session mode is invalid")

        target = _freeze_object(self.target, field_name="review target")
        object.__setattr__(self, "target", target)

    def to_dict(self) -> dict[str, ThawedJsonValue]:
        """返回供本地账本持久化的审查意图。"""
        return {
            "cid": self.cid,
            "sid": self.sid,
            "turn_id": self.turn_id,
            "target": thaw_json(self.target),
            "session_mode": self.session_mode,
        }

    @classmethod
    def from_dict(
        cls,
        value: Mapping[str, ThawedJsonValue],
    ) -> "ReviewIntent":
        """从持久化字典还原并重新校验冻结 Review 请求。"""
        expected = {
            "cid",
            "sid",
            "turn_id",
            "target",
            "session_mode",
        }
        if set(value) != expected:
            raise ValueError("persisted review request fields are invalid")
        identities: dict[str, str] = {}
        for field_name in ("cid", "sid", "turn_id"):
            field_value = value.get(field_name)
            if not isinstance(field_value, str):
                raise TypeError(
                    f"persisted review {field_name} must be a string"
                )
            identities[field_name] = field_value
        target = value.get("target")
        if not isinstance(target, dict):
            raise TypeError("persisted review target must be an object")
        session_mode = value.get("session_mode")
        if session_mode != "create" and session_mode != "existing":
            raise ValueError("persisted review session mode is invalid")
        return cls(
            cid=identities["cid"],
            sid=identities["sid"],
            turn_id=identities["turn_id"],
            target=target,
            session_mode=session_mode,
        )


def _freeze_object(
    value: Mapping[str, JsonValue],
    *,
    field_name: str,
) -> Mapping[str, JsonValue]:
    """校验并冻结一个具名 JSON 对象。"""
    if not isinstance(value, Mapping):
        raise TypeError(f"{field_name} must be an object")
    frozen = freeze_json(dict(value), field_name=field_name)
    if not isinstance(frozen, Mapping):
        raise TypeError(f"{field_name} must be an object")
    return frozen


if __name__ == '__main__':
    pass
