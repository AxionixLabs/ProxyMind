# -*- coding: utf-8 -*-

import pytest
from unittest.mock import Mock

from infrastructure.config.schema import (
    ConfigValidationError,
    validate_config,
)
from infrastructure.mcp.settings import McpConfigError, effective_servers
from protocol.transport.endpoints import ServiceEndpoints


@pytest.mark.parametrize(("group", "names"), [
    ("perf_engine", ["perf_cloud_start", "perf_cloud_status", "perf_cloud_result", "perf_cloud_cancel"]),
    ("sandbox_cloud", ["sandbox_cloud_start", "sandbox_cloud_status", "sandbox_cloud_terminate"]),
])
def test_cloud_groups_are_optional_scoped_mcp_servers(monkeypatch, group, names):
    from agent.adapters.protocol.native_extensions import mcp_config

    endpoint = Mock()
    endpoint.credential_origin.return_value = "https://cloud.test"
    monkeypatch.setattr("infrastructure.mcp.settings.service_endpoints", endpoint)
    user = {"mcp_servers": {"docs": {"command": "local-docs"}}}
    assert effective_servers(user) == user["mcp_servers"]
    endpoint.credential_origin.assert_not_called()
    config = {**user, "hosted_tools": {"groups": {group: True}}}
    servers = effective_servers(config)
    assert list(config["mcp_servers"]) == ["docs"]
    validate_config({"mcp_servers": servers})
    cloud = mcp_config(servers, {})["mcp_servers"]["cloud"]
    assert cloud["enabled_tools"] == names
    assert cloud["url"] == "https://cloud.test/mcp"
    assert cloud["bearer_token_env_var"] == "PIKA_CLOUD_TOKEN"
    assert cloud["tools"][names[0]] == {"approval_mode": "prompt"}
    assert mcp_config(servers, {"cloud": False})["mcp_servers"]["cloud"]["enabled"] is False
    with pytest.raises(McpConfigError):
        effective_servers({**config, "mcp_servers": {"cloud": {"command": "user"}}})


@pytest.mark.parametrize("origin", ["http://example.test", "https://key@example.test", "https://example.test?key=x"])
def test_cloud_service_requires_secure_credential_origin(origin):
    endpoint = ServiceEndpoints(default_domain="https://default.test")
    endpoint.configure(origin)
    with pytest.raises(ValueError):
        endpoint.credential_origin()


def test_cloud_service_respects_user_preference_and_rejects_invalid_origins():
    endpoint = ServiceEndpoints(default_domain="https://default.test", env_name="TEST_SERVICE_PREFERENCE")
    assert endpoint.credential_origin({"domain": "https://configured.test/"}) == "https://configured.test"
    assert endpoint.credential_origin({"domain": ""}) == "https://default.test"
    with pytest.raises(ValueError):
        endpoint.credential_origin({"domain": "http://configured.test"})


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
