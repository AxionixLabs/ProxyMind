# -*- coding: utf-8 -*-

import pytest

from agent.domain.mcp_authorization import McpAuthorizationStatus
from infrastructure.config.mcp_oauth import McpOAuthServerSettings
from frontends.terminal.mcp_authorization import authorization_recovery
from tests.fixtures import public_identifiers as published


@pytest.mark.parametrize("options", [{}, {"oauth": {"scopes": ["read"]}}])
def test_configuration_alone_cannot_establish_a_kernel_login_state(options):
    status = McpOAuthServerSettings.model_validate({"url": "https://example.test/mcp", **options}).authorization
    assert status.state == "unknown"
    assert status.credentials is None and status.verification == "unverified"


@pytest.mark.parametrize("state", ["header", "bearer"])
def test_explicit_rejection_does_not_offer_oauth_login(state):
    status = McpAuthorizationStatus(state, verification="rejected")
    assert status.state == state and status.verification == "rejected"
    hint = authorization_recovery(status, "special name")
    assert hint is not None and '"special name"' in hint and "configured" in hint
    assert "mcp login" not in hint


def test_recovery_names_are_literal_sanitized_registration_names():
    hint = authorization_recovery(McpAuthorizationStatus("not_logged_in"), " odd; $(name)\x1b[31m ")
    assert hint is not None and "exact server name" in hint and "\x1b" not in hint
    assert f"Run {published.COMMAND} mcp login" not in hint
