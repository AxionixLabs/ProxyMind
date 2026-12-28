# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from dataclasses import dataclass

from agent.domain.mcp_oauth import (
    McpOAuthCredentialState,
    McpOAuthErrorCode,
)

McpAuthorizationState = typing.Literal[
    "unknown", "unsupported", "header", "bearer", "oauth", "anonymous",
    "not_logged_in", "reauthorization_required", "unavailable",
]


@dataclass(frozen=True, slots=True)
class McpAuthorizationStatus:
    """供 CLI 和 TUI 展示配置声明及内核返回的认证事实，不持有凭据。"""

    state: McpAuthorizationState = "unknown"
    credentials: McpOAuthCredentialState | None = None
    verification: typing.Literal["unverified", "accepted", "rejected"] = "unverified"
    generation: int | None = None
    expires_at: float | None = None
    error: McpOAuthErrorCode | None = None


if __name__ == '__main__':
    pass
