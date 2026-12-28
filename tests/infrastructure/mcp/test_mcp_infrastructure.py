# -*- coding: utf-8 -*-

import pytest
from mcp import types as mcp_types

from infrastructure.config.schema import (
    ConfigValidationError,
    validate_config,
)
from infrastructure.mcp.values import (
    tool_name_hook,
    truncate_text,
)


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


def test_mcp_values_keep_stable_names_and_bounded_text() -> None:
    server = mcp_types.Implementation(name="Docs API", version="1")

    assert tool_name_hook("search files", server) == (
        "mcp__docs-api__search_files"
    )
    assert truncate_text("abcdefgh", 6) == "abc..."
