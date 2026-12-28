# -*- coding: utf-8 -*-

import pytest

from agent.domain.approvals import (
    McpToolAnnotations,
    mcp_approval_risk,
)


@pytest.mark.parametrize(
    ("annotations", "expected"),
    [
        (McpToolAnnotations(read_only_hint=True, destructive_hint=True), "destructive"),
        (McpToolAnnotations(read_only_hint=True, open_world_hint=True), "open-world"),
        (McpToolAnnotations(read_only_hint=True), "read-only"),
        (McpToolAnnotations(destructive_hint=False, open_world_hint=False), "external write"),
        (McpToolAnnotations(), "unknown"),
    ],
)
def test_mcp_risk_projection_is_stable(
    annotations: McpToolAnnotations,
    expected: str,
) -> None:
    """风险展示按 destructive、open-world、read-only 的固定优先级收敛。"""
    assert mcp_approval_risk(annotations).value == expected
