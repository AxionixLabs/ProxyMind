# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from agent.domain.approvals import (
    ApprovalAction,
    ApprovalDecision,
    ApprovalDecisionSource,
    ApprovalFact,
    ApprovalIdentity,
    ApprovalResolutionReason,
)

__all__ = (
    "ApprovalFactStore",
    "ApprovalPresentationPort",
)


class ApprovalFactStore(typing.Protocol):
    """定义审批事实持久化端口，负责首终态 CAS 和重启读取。"""

    async def record_requested(self, action: ApprovalAction) -> ApprovalFact:
        """记录或幂等返回一次 requested 事实。"""
        ...

    async def resolve(
        self,
        identity: ApprovalIdentity,
        decision: ApprovalDecision,
        *,
        source: ApprovalDecisionSource,
        reason: ApprovalResolutionReason,
        resolved_at: float,
    ) -> ApprovalFact:
        """以首终态规则提交决定并返回权威事实。"""
        ...

    async def abandon(
        self,
        identity: ApprovalIdentity,
        *,
        source: ApprovalDecisionSource,
        reason: ApprovalResolutionReason,
        resolved_at: float,
    ) -> ApprovalFact:
        """把无法继续等待的请求标记为 abandoned。"""
        ...

    async def find(self, identity: ApprovalIdentity) -> ApprovalFact | None:
        """按本地审批身份读取事实，不从前端或日志推断状态。"""
        ...


class ApprovalPresentationPort(typing.Protocol):
    """只负责展示待决审批，不持有授权或执行策略。"""

    async def present(
        self,
        action: ApprovalAction,
    ) -> tuple[ApprovalDecision, ApprovalDecisionSource, ApprovalResolutionReason]:
        """展示动作并返回决定及其真实来源和原因。"""
        ...


if __name__ == '__main__':
    pass
