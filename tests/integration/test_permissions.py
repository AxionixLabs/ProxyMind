# -*- coding: utf-8 -*-


import pytest

from agent.application.approvals.policy import (
    approval_decisions,
    approval_decision_label,
    approval_prompt,
    approval_reason,
)
from agent.domain.policies import (
    PermissionSettings,
    permission_label,
    preset_permissions,
    resolve_permissions,
)
from metadata import const


@pytest.mark.parametrize(
    ("preset", "settings", "label"),
    [
        ("read-only", PermissionSettings("read-only", "on-request"), "Read Only"),
        (
            "auto",
            PermissionSettings("workspace-write", "on-request"),
            "Ask for approval",
        ),
        (
            "full-access",
            PermissionSettings("danger-full-access", "never"),
            "Full Access",
        ),
    ],
)
def test_permission_presets_map_both_policy_axes(
    preset,
    settings,
    label,
) -> None:
    actual = preset_permissions(preset)

    assert actual == settings
    assert actual.preset == preset
    assert permission_label(actual) == label


def test_permission_defaults_follow_entry_type() -> None:
    assert resolve_permissions({}, interactive=True) == (
        PermissionSettings("workspace-write", "on-request")
    )
    assert resolve_permissions({}, interactive=False) == (
        PermissionSettings("read-only", "never")
    )
    assert resolve_permissions(
        {"sandbox_mode": "read-only", "approval_policy": "never"},
        interactive=True,
    ) == PermissionSettings("read-only", "never")
    assert resolve_permissions(
        {"network_access": "enabled"},
        interactive=True,
    ).network_access == "enabled"


def test_approval_card_presentation_is_owned_by_client() -> None:
    approval = {
        "tool": "shell_command",
        "prompt": "server prompt",
        "show_timer": False,
        "decision_labels": {"accept": "server label"},
    }

    assert approval_prompt(approval) == "Would you like to run the following command?"
    assert approval_decision_label("accept") == "Yes, proceed"
    assert approval_decision_label(
        "acceptForSession"
    ) == "Yes, for this session"
    assert approval_decision_label("decline") == "No, continue without it"
    assert approval_decision_label("cancel") == (
        f"No, and tell {const.APP_DESC} what to do differently"
    )
    assert approval_decisions() == [
        "accept", "acceptForSession", "decline"
    ]


def test_approval_uses_amendment_as_second_visible_option() -> None:
    approval = {
        "proposed_execpolicy_amendment": {
            "id": "amendment_1",
            "command_prefix": ["git", "clone"],
            "display": "git clone",
        },
    }

    assert approval_decisions(approval) == [
        "accept", "acceptWithExecpolicyAmendment", "decline"
    ]
    assert approval_decision_label(
        "acceptWithExecpolicyAmendment",
        approval,
    ) == (
        "Yes, and don't ask again for commands that start with `git clone`"
    )


def test_server_available_decisions_are_authoritative() -> None:
    assert approval_decisions({
        "available_decisions": ["accept", "decline"],
    }) == ["accept", "decline"]


def test_server_amendment_option_requires_matching_proposal() -> None:
    assert approval_decisions({
        "available_decisions": [
            "accept",
            "acceptWithExecpolicyAmendment",
            "decline",
        ],
    }) == ["accept", "decline"]


@pytest.mark.parametrize(
    "proposal",
    (
        None,
        {},
        {"id": "amendment_1", "command_prefix": [], "display": "git clone"},
        {"id": "", "command_prefix": ["git", "clone"], "display": "git clone"},
        {"id": "amendment_1", "command_prefix": ["git", "clone"], "display": ""},
    ),
)
def test_invalid_amendment_keeps_session_option(proposal) -> None:
    approval = {"proposed_execpolicy_amendment": proposal}

    assert approval_decisions(approval) == [
        "accept", "acceptForSession", "decline"
    ]


def test_approval_reason_uses_retry_then_approval_then_justification() -> None:
    assert approval_reason({
        "retry_reason": "retry",
        "approval_reason": "policy",
        "justification": "user",
    }) == "retry"
    assert approval_reason({
        "approval_reason": "policy",
        "justification": "user",
    }) == "policy"
    assert approval_reason({"reason": "policy"}) == "policy"
    assert approval_reason({"justification": "user"}) == "user"
