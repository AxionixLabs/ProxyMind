# -*- coding: utf-8 -*-

import time

import jwt
import pytest

from protocol.transport import config
from protocol.transport import auth as service_auth


def test_local_service_endpoint_and_token_claims(monkeypatch: pytest.MonkeyPatch) -> None:
    now = int(time.time())
    monkeypatch.setattr(service_auth.time, "time", lambda: now)
    assert config.MCP_ED == "/tools/mcp"
    assert config.MCP_SERVER_NAME == "tool-service"
    assert not hasattr(config, "MASTER")
    key = b"test-host-credential"
    grants = set()
    for profile in ("probe", "app", "api"):
        token = service_auth.manufacture_token(key) if profile == "probe" else service_auth.manufacture_token(key, profile=profile)
        assert jwt.get_unverified_header(token)["kid"] == str(now // 300)
        claims = jwt.decode(
            token,
            service_auth.derive_hs256_secret(key, ts=now),
            algorithms=["HS256"],
            issuer="https://auth.tools.local/issuer",
            audience="tool-service-mcp",
        )
        assert claims["scope"] == "profiled"
        assert claims["profile"] == profile
        assert claims["sub"] == "local-user"
        assert claims["exp"] - claims["iat"] == 3600
        grants.add(claims["jti"])
    assert len(grants) == 3


def test_local_service_rejects_invalid_profile_and_lifetime() -> None:
    key = b"test-host-credential"
    with pytest.raises(ValueError, match="authentication key"):
        service_auth.manufacture_token(b"")
    with pytest.raises(ValueError, match="profile"):
        service_auth.manufacture_token(key, profile="unknown")
    for ttl in (0, -1, 3601, True):
        with pytest.raises(ValueError, match="lifetime"):
            service_auth.manufacture_token(key, ttl_sec=ttl)
