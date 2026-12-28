# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import (
    Callable,
    Mapping,
)
from dataclasses import (
    dataclass,
    field,
)

from agent.application.tools.context import ToolHandlerContext
from agent.application.tools.results import LocalToolResult

__all__ = (
    "ClientTool",
    "ToolHandler",
)


ToolHandler: typing.TypeAlias = Callable[
    [dict[str, typing.Any], ToolHandlerContext],
    typing.Awaitable[LocalToolResult],
]


@dataclass(frozen=True, slots=True)
class ClientTool:
    """定义本地工具的稳定描述与调用入口，不包含具体传输对象。"""

    name: str
    description: str
    input_schema: Mapping[str, typing.Any]
    handler: ToolHandler
    meta: Mapping[str, typing.Any] = field(default_factory=dict)


if __name__ == '__main__':
    pass
