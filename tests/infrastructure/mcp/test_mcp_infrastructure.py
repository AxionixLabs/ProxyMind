# -*- coding: utf-8 -*-

import pytest

from infrastructure.config.schema import (
    ConfigValidationError,
    validate_config,
)
from infrastructure.mcp.errors import summarize_exception
from infrastructure.mcp.settings import (
    McpConfigError,
    effective_servers,
)


def test_mcp_failure_shows_one_redacted_cause_without_exception_labels():
    error = ExceptionGroup("wrapper", [
        OSError(""),
        RuntimeError("Connection failed: https://example.test/path?api_key=private"),
        ValueError("secondary"),
    ])
    assert summarize_exception(error) == "Connection failed: https://example.test/path?<redacted>"


def test_only_user_declared_mcp_servers_are_available():
    assert effective_servers({}) == {}
    servers = {
        "cloud": {"command": "my-command"},
        "remote": {"url": "https://example.test/mcp", "bearer_token_env_var": "USER_TOKEN"},
    }
    validate_config({"mcp_servers": servers})
    assert effective_servers({"mcp_servers": servers}) == servers
    with pytest.raises(McpConfigError):
        effective_servers({"mcp_servers": []})


def test_mcp_approval_modes_are_validated_at_config_boundary() -> None:
    validate_config({
        "mcp_servers": {
            "docs": {
                "command": "runner",
                "default_tools_approval_mode": "writes",
                "tools": {
                    "publish": {"approval_mode": "prompt"},
                },
            },
        },
    })

    with pytest.raises(ConfigValidationError, match="approval_mode"):
        validate_config({
            "mcp_servers": {
                "docs": {
                    "command": "runner",
                    "tools": {
                        "publish": {"approval_mode": "sometimes"},
                    },
                },
            },
        })
