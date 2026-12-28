# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from .models import (
    McpApprovalRisk,
    McpToolAnnotations,
)


def mcp_approval_risk(
    annotations: McpToolAnnotations,
) -> McpApprovalRisk:
    """按保守优先级把 MCP 注解归约为单一展示风险。"""
    if annotations.destructive_hint:
        return McpApprovalRisk.DESTRUCTIVE
    if annotations.open_world_hint:
        return McpApprovalRisk.OPEN_WORLD
    if annotations.read_only_hint:
        return McpApprovalRisk.READ_ONLY
    if (
        annotations.destructive_hint is False
        and annotations.open_world_hint is False
    ):
        return McpApprovalRisk.EXTERNAL_WRITE
    return McpApprovalRisk.UNKNOWN


if __name__ == '__main__':
    pass
