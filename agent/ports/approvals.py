# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Mapping

__all__ = (
    "ApprovalCoordinatorPort",
    "ApprovalOutcomePort",
)


class ApprovalOutcomePort(typing.Protocol):
    """定义审批协调返回的稳定决定字段。"""

    decision: str
    source: str
    reason: str


@typing.runtime_checkable
class ApprovalCoordinatorPort(typing.Protocol):
    """定义单轮等待用户或策略审批决定的异步端口。"""

    async def request_outcome(
        self,
        approval: Mapping[str, typing.Any],
    ) -> ApprovalOutcomePort:
        """提交审批请求并返回决定来源和原因。"""
        ...


if __name__ == '__main__':
    pass
