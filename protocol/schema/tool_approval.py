# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

ToolApprovalKind: typing.TypeAlias = typing.Literal[
    "command",
    "write_stdin",
    "apply_patch",
    "network_access",
    "request_permissions",
    "mcp_tool_call",
]

ToolApprovalDecision: typing.TypeAlias = typing.Literal[
    "accept",
    "acceptForSession",
    "acceptWithExecpolicyAmendment",
    "applyNetworkPolicyAmendment",
    "grantForTurn",
    "grantForTurnWithStrictAutoReview",
    "grantForSession",
    "decline",
    "cancel",
]

TOOL_APPROVAL_DECISIONS: frozenset[ToolApprovalDecision] = frozenset[
    ToolApprovalDecision
]({
    "accept",
    "acceptForSession",
    "acceptWithExecpolicyAmendment",
    "applyNetworkPolicyAmendment",
    "grantForTurn",
    "grantForTurnWithStrictAutoReview",
    "grantForSession",
    "decline",
    "cancel",
})

TOOL_APPROVAL_DECISIONS_BY_KIND: dict[ToolApprovalKind, frozenset[str]] = {
    "command": frozenset({
        "accept", "acceptForSession", "acceptWithExecpolicyAmendment",
        "decline", "cancel",
    }),
    "write_stdin": frozenset({
        "accept", "acceptForSession", "decline", "cancel",
    }),
    "apply_patch": frozenset({
        "accept", "acceptForSession", "decline", "cancel",
    }),
    "network_access": frozenset({
        "accept", "acceptForSession", "applyNetworkPolicyAmendment",
        "decline", "cancel",
    }),
    "request_permissions": frozenset({
        "grantForTurn", "grantForTurnWithStrictAutoReview", "grantForSession",
        "decline", "cancel",
    }),
    "mcp_tool_call": frozenset({"accept", "decline", "cancel"}),
}


if __name__ == '__main__':
    pass
