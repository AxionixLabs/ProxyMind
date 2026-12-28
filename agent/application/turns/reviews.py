# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Mapping

from agent.protocol import (
    ReviewIntent,
    SubmitReviewCommand,
)
from agent.protocol.json_value import JsonValue
from protocol.schema.review import (
    ReviewBaseBranchTarget,
    ReviewCommitTarget,
    ReviewCustomTarget,
    ReviewTarget,
    ReviewUncommittedTarget,
    parse_review_target,
)


def create_review_command(
    *,
    local_session_id: str,
    cid: str,
    sid: str,
    turn_id: str,
    target: ReviewTarget,
    environment_snapshot: Mapping[str, JsonValue] | None,
    session_mode: typing.Literal["create", "existing"],
) -> SubmitReviewCommand:
    """冻结本地审查目标，执行时由内核绑定当前模型与只读策略。"""
    return SubmitReviewCommand.create(
        session_id=local_session_id,
        request=ReviewIntent(
            cid=cid,
            sid=sid,
            turn_id=turn_id,
            session_mode=session_mode,
            target=target.request_payload(),
        ),
        environment_snapshot=environment_snapshot,
    )


def review_target_hint(target: ReviewTarget) -> str:
    """返回提交准备和 Review 启动态共享的目标摘要。"""
    if isinstance(target, ReviewUncommittedTarget):
        return "current changes"
    if isinstance(target, ReviewBaseBranchTarget):
        return f"changes against '{target.branch}'"
    if isinstance(target, ReviewCommitTarget):
        title = f": {target.title}" if target.title else ""
        return f"commit {target.sha[:7]}{title}"
    if isinstance(target, ReviewCustomTarget):
        return target.instructions
    raise TypeError("unsupported Review target")


def review_request_hint(request: ReviewIntent) -> str:
    """从已校验的冻结请求恢复 Review 目标摘要。"""
    if not isinstance(request, ReviewIntent):
        raise TypeError("review request is required")
    target = request.to_dict()["target"]
    return review_target_hint(parse_review_target(target))


if __name__ == '__main__':
    pass
