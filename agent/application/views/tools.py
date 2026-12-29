# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import (
    dataclass,
    field,
)

from protocol.schema.json_value import JsonObject

ToolResultStatus: typing.TypeAlias = typing.Literal[
    "completed", "failed", "declined", "cancelled",
]


@dataclass(frozen=True, slots=True)
class ToolStartView:
    """描述普通工具开始执行时的展示数据。"""

    name: str
    arguments: dict[str, typing.Any]
    call_id: str = ""


@dataclass(frozen=True, slots=True)
class GenericToolResultView:
    """描述普通工具执行结果的展示数据。"""

    name: str
    text: str
    status: ToolResultStatus
    call_id: str = ""
    arguments: JsonObject = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """从真实结果终态派生成功标记。"""
        return self.status == "completed"


@dataclass(frozen=True, slots=True)
class NativeToolResultView:
    """描述原生编码工具执行结果的展示数据。"""

    name: str
    arguments: dict[str, typing.Any]
    status: ToolResultStatus
    data: typing.Any
    cost_ms: int | None
    call_id: str = ""
    text: str = ""

    @property
    def ok(self) -> bool:
        """从工具终态派生成功标记，保留未获批准的事实。"""
        return self.status == "completed"


if __name__ == '__main__':
    pass
