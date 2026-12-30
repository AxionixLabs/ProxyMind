# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import (
    Awaitable,
    Callable,
)
from dataclasses import dataclass

from .mcp_session import McpSessionPort


__all__ = (
    "BeforeToolSession",
    "ToolRuntimeBuilder",
    "ToolRuntimePort",
    "ToolRuntimeSources",
    "ToolSessionCallback",
    "ToolSessionFactory",
)


SessionResult = typing.TypeVar("SessionResult")

ToolSessionCallback: typing.TypeAlias = Callable[
    [
        McpSessionPort,
        list[dict[str, typing.Any]],
    ],
    Awaitable[SessionResult],
]
BeforeToolSession: typing.TypeAlias = Callable[[], Awaitable[None] | None]
ToolSessionFactory: typing.TypeAlias = Callable[
    [],
    typing.AsyncContextManager[McpSessionPort],
]


class ToolRuntimePort(typing.Protocol):
    """定义一次模型 Turn 获取组合工具会话的生命周期入口。"""

    async def with_session(
        self,
        pref_config: dict[str, typing.Any],
        function: ToolSessionCallback[SessionResult],
        before_user_flow: BeforeToolSession | None = None,
    ) -> SessionResult:
        """建立工具会话，在其生命周期内执行调用方用例。"""
        ...


@dataclass(frozen=True, slots=True)
class ToolRuntimeSources:
    """绑定工具运行时读取动态来源所需的最小 provider。

    provider 必须返回当前 Controller 生命周期内的权威实例；运行时只在一次会话开始时
    读取一次。
    """

    service_linked: Callable[[], bool]

    def __post_init__(self) -> None:
        """在组合边界拒绝缺失或不可调用的 provider。"""
        providers = (
            self.service_linked,
        )
        if not all(callable(provider) for provider in providers):
            raise TypeError("tool runtime source providers must be callable")


ToolRuntimeBuilder: typing.TypeAlias = Callable[
    [ToolRuntimeSources],
    ToolRuntimePort,
]


if __name__ == '__main__':
    pass
