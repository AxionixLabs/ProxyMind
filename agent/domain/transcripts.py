# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import math
import typing
from dataclasses import (
    dataclass,
    field,
    replace,
)

from agent.domain.tool_policy import CUA_REPL_JS_TOOL

__all__ = (
    "TranscriptActor",
    "TranscriptEntry",
    "TranscriptReplay",
)


TranscriptActor: typing.TypeAlias = typing.Literal[
    "user",
    "assistant",
    "system",
    "tool",
]


@dataclass(frozen=True, slots=True)
class TranscriptEntry:
    """描述会话记录中的单个结构化事件。"""

    timestamp: str
    event: str
    session_id: str
    turn_id: str | None
    actor: TranscriptActor | None
    payload: dict[str, typing.Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, value: typing.Any) -> "TranscriptEntry":
        """把结构化对象解析为会话事件。"""
        if not isinstance(value, dict):
            raise ValueError("transcript entry must be an object")

        timestamp = _required_text(value.get("timestamp"), "timestamp")
        event = _required_text(value.get("event"), "event")
        session_id = _required_text(value.get("session_id"), "session_id")

        turn_value = value.get("turn_id")
        if turn_value is not None and not isinstance(turn_value, str):
            raise ValueError("transcript turn_id must be a string or null")
        turn_id = str(turn_value or "").strip() or None

        actor_value = value.get("actor")
        if actor_value is not None and (
            not isinstance(actor_value, str)
            or actor_value not in ("user", "assistant", "system", "tool")
        ):
            raise ValueError("transcript actor is invalid")

        payload = value.get("payload", {})
        if not isinstance(payload, dict):
            raise ValueError("transcript payload must be an object")

        return cls(
            timestamp=timestamp,
            event=event,
            session_id=session_id,
            turn_id=turn_id,
            actor=actor_value,
            payload=dict(payload),
        )

    def to_dict(self) -> dict[str, typing.Any]:
        """返回可逐行序列化的事件对象。"""
        return {
            "timestamp": self.timestamp,
            "event": self.event,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "actor": self.actor,
            "payload": _json_value(self.payload),
        }


class TranscriptReplay:
    """把持久事件归并为可恢复的消息和工具记录。"""

    def __init__(self, entries: typing.Iterable[TranscriptEntry]) -> None:
        self.entries = tuple(entries)

    @staticmethod
    def _supersedes_assistant(
        marker: TranscriptEntry,
        item: TranscriptEntry,
    ) -> bool:
        """判断替换标记是否覆盖指定助手消息。"""
        if item.actor != "assistant" or item.turn_id != marker.turn_id:
            return False

        scope = _payload_text(marker.payload, "scope")
        supersedes_item_id = _payload_text(marker.payload, "supersedes_item_id")
        if supersedes_item_id:
            return _payload_text(item.payload, "item_id") == supersedes_item_id

        marker_epoch = _payload_positive_int(marker.payload, "presentation_epoch")
        item_epoch = _payload_positive_int(item.payload, "presentation_epoch")
        if marker_epoch is None or item_epoch is None:
            return False
        if scope == "presentation":
            return item_epoch <= marker_epoch
        if scope != "response" or item_epoch != marker_epoch:
            return False

        marker_round = _payload_positive_int(marker.payload, "round")
        marker_attempt = _payload_positive_int(marker.payload, "attempt")
        item_round = _payload_positive_int(item.payload, "round")
        item_attempt = _payload_positive_int(item.payload, "attempt")
        return (
            marker_round is not None
            and marker_attempt is not None
            and item_round == marker_round
            and item_attempt is not None
            and item_attempt < marker_attempt
        )

    def build(self) -> tuple[TranscriptEntry, ...]:
        """返回完成更新合并和工具调用配对后的事件。"""
        replay: list[TranscriptEntry] = []
        user_by_turn: dict[str, int] = {}
        last_user_index: int | None = None
        compacted_items: dict[tuple[str | None, str], tuple[int, int]] = {}

        for entry in self.entries:
            if entry.event == "message.superseded" and entry.actor == "assistant":
                replay = [
                    item
                    for item in replay
                    if not self._supersedes_assistant(entry, item)
                ]
                continue

            if entry.event == "message.created":
                content = entry.payload.get("content")
                if entry.actor not in {"user", "assistant"}:
                    continue
                if not isinstance(content, str) or not content:
                    continue
                if entry.actor == "assistant":
                    item_id = _payload_text(entry.payload, "item_id")
                    target = next(
                        (
                            index
                            for index in range(len(replay) - 1, -1, -1)
                            if (
                                item_id
                                and replay[index].actor == "assistant"
                                and replay[index].turn_id == entry.turn_id
                                and _payload_text(
                                    replay[index].payload,
                                    "item_id",
                                ) == item_id
                            )
                        ),
                        None,
                    )
                    if target is not None:
                        previous = replay[target]
                        replay[target] = replace(
                            entry,
                            payload={**previous.payload, **entry.payload},
                        )
                        continue
                replay.append(entry)
                if entry.actor == "user":
                    last_user_index = len(replay) - 1
                    if entry.turn_id:
                        user_by_turn[entry.turn_id] = last_user_index
                continue

            if entry.event == "message.updated" and entry.actor == "assistant":
                item_id = _payload_text(entry.payload, "item_id")
                content = entry.payload.get("content")
                if not item_id or not isinstance(content, str):
                    continue
                target = next(
                    (
                        index
                        for index in range(len(replay) - 1, -1, -1)
                        if (
                        replay[index].actor == "assistant"
                        and (
                            not entry.turn_id
                            or replay[index].turn_id == entry.turn_id
                        )
                        and _payload_text(
                        replay[index].payload,
                        "item_id",
                    ) == item_id
                    )
                    ),
                    None,
                )
                if target is not None:
                    if content:
                        previous = replay[target]
                        replay[target] = replace(
                            previous,
                            payload={**previous.payload, **entry.payload},
                        )
                    else:
                        replay.pop(target)
                continue

            if entry.event == "message.updated" and entry.actor == "user":
                content = entry.payload.get("content")
                if not isinstance(content, str) or not content:
                    continue
                target = (
                    user_by_turn.get(entry.turn_id)
                    if entry.turn_id
                    else last_user_index
                )
                if target is not None:
                    previous = replay[target]
                    replay[target] = replace(
                        previous,
                        payload={**previous.payload, **entry.payload},
                    )
                continue

            if entry.event in {"context.compacted", "context.compaction.failed"}:
                item_id = _payload_text(entry.payload, "item_id")
                event_seq = _payload_positive_int(entry.payload, "event_seq")
                if item_id and event_seq is not None:
                    identity = (entry.turn_id, item_id)
                    previous = compacted_items.get(identity)
                    if previous is not None:
                        previous_event_seq, previous_index = previous
                        if event_seq <= previous_event_seq:
                            continue
                        replay[previous_index] = entry
                        compacted_items[identity] = (
                            event_seq,
                            previous_index,
                        )
                        continue
                    compacted_items[identity] = (event_seq, len(replay))
                replay.append(entry)
                continue

            if entry.event in {
                "tool.started",
                "tool.completed",
                "tool.failed",
                "plan.updated",
                "context.compaction.observation_stopped",
                "turn.failed",
                "turn.incomplete",
                "turn.interrupted",
            }:
                replay.append(entry)

        return self._merge_tool_calls(replay)

    @staticmethod
    def _merge_tool_calls(entries: list[TranscriptEntry]) -> tuple[TranscriptEntry, ...]:
        """在助手消息的撤回与替换结束后，按稳定位置合并工具调用。"""
        replay: list[TranscriptEntry] = []
        positions: dict[str, int] = {}
        for entry in entries:
            if entry.event not in {"tool.started", "tool.completed", "tool.failed"}:
                replay.append(entry)
                continue

            name = _payload_text(entry.payload, "name")
            starting = entry.event == "tool.started"
            if starting and name == "apply_patch" and not isinstance(entry.payload.get("patch_preview"), dict):
                continue

            call_id = _payload_text(entry.payload, "call_id")
            target = positions.get(call_id)
            if target is not None and _payload_text(replay[target].payload, "name") == CUA_REPL_JS_TOOL:
                previous = replay[target]
                if previous.session_id != entry.session_id or (
                    previous.turn_id and entry.turn_id and previous.turn_id != entry.turn_id
                ) or (name and name != CUA_REPL_JS_TOOL):
                    target = None
                elif starting or previous.event != "tool.started":
                    continue

            if starting or target is None:
                if call_id and (starting or name == CUA_REPL_JS_TOOL):
                    positions[call_id] = len(replay)
                replay.append(entry)
                continue

            started = replay[target]
            tool = _payload_text(started.payload, "name")
            payload = {**started.payload, **entry.payload}
            if tool == CUA_REPL_JS_TOOL:
                initial = started.payload.get("arguments")
                final = entry.payload.get("arguments")
                if isinstance(initial, dict):
                    payload["arguments"] = {**initial, **final} if isinstance(final, dict) else initial
            else:
                del positions[call_id]
                if entry.event == "tool.failed" and tool == "apply_patch":
                    replay.append(entry)
                    continue
            replay[target] = replace(
                entry,
                turn_id=entry.turn_id or started.turn_id,
                payload=payload,
            )

        return tuple(replay)


def _required_text(value: typing.Any, field_name: str) -> str:
    """返回必填文本字段并拒绝空值。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"transcript {field_name} must be a non-empty string")
    return value.strip()


def _payload_text(payload: dict[str, typing.Any], key: str) -> str:
    """返回事件载荷中的非空文本字段。"""
    value = payload.get(key)
    return str(value).strip() if isinstance(value, str) else ""


def _payload_positive_int(
    payload: dict[str, typing.Any],
    key: str,
) -> int | None:
    """返回事件载荷中的正整数字段。"""
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _json_value(value: typing.Any) -> typing.Any:
    """递归转换为可稳定写入 JSON 的普通值。"""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, dict):
        return {
            str(key): _json_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_value(item) for item in value]
    return str(value)


if __name__ == '__main__':
    pass
