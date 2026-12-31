# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from agent.application.approvals.amendments import (
    ExecPolicyAmendmentProposal,
    approval_execpolicy_amendment,
)
from metadata import const
from protocol.schema.tool_approval import (
    TOOL_APPROVAL_DECISIONS,
    TOOL_APPROVAL_DECISIONS_BY_KIND,
)
from .models import (
    ApprovalDecisionValue,
    normalize_approval_decision,
)

DEFAULT_APPROVAL_DECISIONS: tuple[ApprovalDecisionValue, ...] = (
    "accept",
    "acceptForSession",
    "decline",
)

DECISION_LABELS: dict[str, str] = {
    "accept": "Yes, proceed",
    "acceptForSession": "Yes, for this session",
    "acceptAndRemember": "Yes, and don't ask again for this MCP tool",
    "acceptWithExecpolicyAmendment": "Yes, and don't ask again for this command prefix",
    "applyNetworkPolicyAmendment": "Yes, and allow this host in the future",
    "denyWithNetworkPolicyAmendment": "No, and block this host in the future",
    "grantForTurn": "Yes, grant these permissions for this turn",
    "grantForTurnWithStrictAutoReview": "Yes, grant for this turn with strict auto review",
    "grantForSession": "Yes, grant these permissions for this session",
    "decline": "No, continue without it",
    "cancel": f"No, and tell {const.APP_DESC} what to do differently",
}


def approval_reason(approval: dict[str, typing.Any]) -> str:
    """按重试、审批和调用说明的优先级读取最终理由。"""
    for field_name in (
            "retry_reason",
            "approval_reason",
            "justification",
            "reason",
    ):
        value = str(approval.get(field_name) or "").strip()
        if value:
            return value
    return ""


def approval_decisions(
    approval: dict[str, typing.Any] | None = None
) -> list[ApprovalDecisionValue]:
    """返回审批请求声明的可用决策集合。"""
    if isinstance(approval, dict) and "available_decisions" in approval:
        raw_decisions = approval.get("available_decisions")
        if not isinstance(raw_decisions, (list, tuple)):
            raise ValueError("available_decisions must be an array")
        decisions: list[ApprovalDecisionValue] = []

        seen: set[str] = set()

        kind = str(approval.get("kind") or "command").strip()

        allowed_for_kind = (
            frozenset({"accept", "decline", "cancel"})
            if kind == "computer" else TOOL_APPROVAL_DECISIONS_BY_KIND.get(kind)
        )
        if allowed_for_kind is None:
            raise ValueError(f"unsupported approval kind: {kind}")
        local_mcp = (
            kind == "mcp_tool_call"
            and (approval.get("_local_mcp_approval") is True or approval.get("kernel_approval") is True)
        )

        for raw_decision in raw_decisions:
            decision = str(raw_decision or "").strip()
            if not decision:
                raise ValueError("available_decisions contains an empty item")
            if decision in seen:
                continue
            if (
                decision == "denyWithNetworkPolicyAmendment"
                and kind == "network_access" and approval.get("kernel_approval") is True
                and approval.get("proposed_network_deny_amendment") == {
                    "host": approval.get("host"), "action": "deny",
                }
            ):
                seen.add(decision)
                decisions.append(decision)
                continue
            if (
                decision not in TOOL_APPROVAL_DECISIONS
                and not (local_mcp and decision == "acceptAndRemember")
            ):
                raise ValueError(f"unsupported approval decision: {decision}")
            if (
                decision not in allowed_for_kind
                and not (
                    local_mcp
                    and decision in {"acceptForSession", "acceptAndRemember"}
                )
            ):
                raise ValueError(
                    f"approval decision is invalid for kind: {kind}"
                )
            seen.add(decision)
            decisions.append(normalize_approval_decision(decision))
        if approval_execpolicy_amendment(approval) is None:
            decisions = [
                decision
                for decision in decisions
                if decision != "acceptWithExecpolicyAmendment"
            ]
        return decisions

    kind = str(approval.get("kind") or "command") if isinstance(approval, dict) else "command"
    kind_defaults: dict[str, list[ApprovalDecisionValue]] = {
        "request_permissions": [
            "grantForTurn",
            "grantForTurnWithStrictAutoReview",
            "grantForSession",
            "decline",
        ],
        "mcp_tool_call": ["accept", "decline", "cancel"],
        "computer": ["accept", "decline", "cancel"],
    }
    decisions = list(kind_defaults.get(kind, DEFAULT_APPROVAL_DECISIONS))
    if kind == "command" and approval_execpolicy_amendment(approval) is not None:
        decisions[1] = "acceptWithExecpolicyAmendment"
    return decisions


def _approval_prompt_noun(approval: dict[str, typing.Any]) -> str:
    """返回审批提示中使用的操作类型名称。"""
    tool = str(approval.get("tool") or "").strip()

    if tool in {"", "shell_command", "exec_command"}:
        return "command"
    if tool == "write_stdin":
        return "session input"
    if tool == "apply_patch":
        return "patch"

    return "tool action"


def approval_decision_label(
    decision: str,
    approval: dict[str, typing.Any] | None = None,
    *,
    amendment: ExecPolicyAmendmentProposal | None = None,
    kind: str = "",
) -> str:
    """返回客户端定义的审批选项展示文案。"""
    if kind == "mcp_tool_call":
        return {
            "accept": "Allow",
            "acceptForSession": "Allow for this session",
            "acceptAndRemember": "Always allow",
            "decline": "Deny",
            "cancel": "Cancel",
        }.get(decision, decision)
    if decision == "acceptWithExecpolicyAmendment":
        amendment = amendment or approval_execpolicy_amendment(approval)
        if amendment is not None:
            return (
                "Yes, and don't ask again for commands that start with "
                f"`{amendment.display}`"
            )
    if decision == "decline":
        return {
            "command": "No, continue without running it",
            "write_stdin": "No, continue without sending it",
            "apply_patch": "No, continue without applying it",
            "network_access": "No, continue without network access",
            "request_permissions": "No, continue without permissions",
        }.get(kind, DECISION_LABELS["decline"])
    return DECISION_LABELS.get(decision, decision)


def approval_prompt(approval: dict[str, typing.Any] | None) -> str:
    """按工具类型生成客户端审批询问文案。"""
    noun = _approval_prompt_noun(approval or {})
    if noun == "command":
        return "Would you like to run the following command?"
    if noun == "patch":
        return "Would you like to make the following edits?"
    return f"Would you like to approve the following {noun}?"


if __name__ == '__main__':
    pass
