# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from agent.application.turns.run_result import RunResult
from agent.protocol import (
    ReviewStreamRequest,
    RunCommand,
    SubmitReviewCommand,
)
from agent.protocol.json_value import ThawedJsonValue

__all__ = (
    "ReviewCommandExecutor",
)


class _ReviewTurnOperation(typing.Protocol):
    """执行一次已持久化 Review 请求且不拥有本地 Run 状态。"""

    async def __call__(
        self,
        request: ReviewStreamRequest,
        environment_snapshot: dict[str, ThawedJsonValue] | None,
    ) -> RunResult:
        """提交或观察冻结请求并返回权威终态结果。"""
        ...


class ReviewCommandExecutor:
    """在本地操作前持久化完整 Review 请求。"""

    def __init__(
        self,
        operation: _ReviewTurnOperation,
    ) -> None:
        """绑定只读审查操作，复用宿主命令持久化。"""
        if not callable(operation):
            raise TypeError("review turn operation must be callable")
        self._operation = operation

    async def __call__(self, command: RunCommand) -> RunResult:
        """保存冻结事实后执行一次 Review 本地操作。"""
        if not isinstance(command, SubmitReviewCommand):
            raise TypeError(
                "review command executor requires SubmitReviewCommand"
            )
        return await self._operation(
            command.request,
            command.environment_snapshot_value(),
        )


if __name__ == '__main__':
    pass
