# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Mapping
from dataclasses import (
    dataclass,
    field,
)
from types import MappingProxyType

from agent.protocol.commands import GoalRun
from .context import TurnContext

__all__ = ("TurnExecution",)


@dataclass(frozen=True, slots=True)
class TurnExecution:
    """保存已经固定身份、会话的模型执行。"""

    context: TurnContext
    message: str
    metadata: typing.Mapping[str, typing.Any] = field(default_factory=dict)
    additional_context: tuple[str, ...] = ()
    system_message: str = ""
    input_payload: typing.Mapping[str, typing.Any] = field(default_factory=dict)
    goal: GoalRun | None = None

    def __post_init__(self) -> None:
        """固定执行元数据并校验会话标识一致。"""
        if not isinstance(self.context, TurnContext):
            raise TypeError("turn context is required")
        if not isinstance(self.message, str):
            raise TypeError("turn message must be a string")
        if not isinstance(self.additional_context, (tuple, list)):
            raise TypeError("turn additional context must be a sequence")
        if not isinstance(self.system_message, str):
            raise TypeError("turn system message must be a string")
        if not isinstance(self.input_payload, Mapping):
            raise TypeError("turn input payload must be a mapping")

        additional_context: list[str] = []
        for value in self.additional_context:
            if not isinstance(value, str):
                raise TypeError("turn additional context entries must be strings")
            normalized = value.strip()
            if normalized:
                additional_context.append(normalized)


        metadata = dict(self.metadata)

        expected = {
            "cid": self.context.cid,
            "sid": self.context.sid,
        }

        for key, value in expected.items():
            provided = str(metadata.get(key) or "").strip()
            if provided and provided != value:
                raise ValueError(f"turn metadata {key} does not match context")
            metadata[key] = value

        object.__setattr__(self, "metadata", MappingProxyType(metadata))
        object.__setattr__(self, "additional_context", tuple(additional_context))
        object.__setattr__(self, "system_message", self.system_message.strip())
        object.__setattr__(
            self,
            "input_payload",
            MappingProxyType({
                **dict(self.input_payload),
                "content": self.message,
            }),
        )


if __name__ == '__main__':
    pass
