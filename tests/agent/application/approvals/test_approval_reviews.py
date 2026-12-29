# -*- coding: utf-8 -*-

import pytest

from agent.application.approvals.fingerprints import approval_action_fingerprint


@pytest.mark.parametrize(
    ("kind", "payload", "changed_field", "changed_value"),
    (
        (
            "command",
            {
                "command": ["curl", "https://example.com"],
                "cwd": ".",
                "sandbox_permissions": "use_default",
            },
            "sandbox_permissions",
            "with_additional_permissions",
        ),
        (
            "write_stdin",
            {"session_id": "terminal-1", "input": "yes\n", "control": "none"},
            "control",
            "terminate",
        ),
        (
            "apply_patch",
            {
                "environment_id": "workspace",
                "patch": "diff",
                "files": ["a.py"],
            },
            "environment_id",
            "outside-workspace",
        ),
        (
            "network_access",
            {
                "target": "https://example.com",
                "host": "example.com",
                "port": 443,
            },
            "host",
            "other.example.com",
        ),
        (
            "request_permissions",
            {"permissions": {"network": ["example.com"]}},
            "permissions",
            {"network": ["other.example.com"]},
        ),
        (
            "mcp_tool_call",
            {
                "server": "github",
                "tool_name": "read_issue",
                "arguments": {"number": 1},
                "mcp_request_id": "request-1",
                "annotations": {"readOnlyHint": True},
            },
            "annotations",
            {"readOnlyHint": False},
        ),
    ),
)
def test_review_action_fingerprint_covers_security_fields(
    kind: str,
    payload: dict[str, object],
    changed_field: str,
    changed_value: object,
) -> None:
    changed = dict(payload)
    changed[changed_field] = changed_value

    assert approval_action_fingerprint(
        payload,
        kind,
    ) != approval_action_fingerprint(changed, kind)
