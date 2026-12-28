# -*- coding: utf-8 -*-

import base64
import hashlib
import hmac
import json
import time
from types import SimpleNamespace

import jwt
import pytest

from metadata import const
from protocol.transport import config
from protocol.transport import auth as service_auth


def _decode_token_part(value: str) -> dict[str, object]:
    padding = "=" * (-len(value) % 4)
    return json.loads(base64.b64decode(value + padding))


def test_credentials_are_required_and_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    deployment: dict[str, str] = {}
    monkeypatch.setattr(config, "os", SimpleNamespace(environ=deployment))
    with pytest.raises(RuntimeError, match="RUNTIME_SERVICE_SECRET"):
        service_auth.build_service_headers()
    deployment["RUNTIME_SERVICE_SECRET"] = " runtime-signing "
    with pytest.raises(RuntimeError, match="AGENT_CLIENT_TOKEN"):
        config.agent_client_token()
    deployment["AGENT_CLIENT_TOKEN"] = " subscription "
    assert config.agent_client_token() == "subscription"
    assert config.service_secret() == "runtime-signing"


def test_local_service_endpoint_and_token_claims(monkeypatch: pytest.MonkeyPatch) -> None:
    now = int(time.time())
    monkeypatch.setattr(service_auth.time, "time", lambda: now)
    assert config.MCP_ED == "/tools/mcp"
    assert config.MCP_SERVER_NAME == "tool-service"
    claims = jwt.decode(
        service_auth.manufacture_token(),
        service_auth.derive_hs256_secret(ts=now),
        algorithms=["HS256"],
        issuer="https://auth.tools.local/issuer",
        audience="tool-service-mcp",
    )
    assert claims["scope"] == "user"


def test_service_headers_preserve_signed_wire_contract(monkeypatch) -> None:
    assert const.SERVICE_NAME == "agent-client"
    monkeypatch.setattr(config, "service_secret", lambda: "test-service-signing")
    monkeypatch.setattr(service_auth.time, "time", lambda: 1_000)
    monkeypatch.setattr(
        service_auth.secrets,
        "token_hex",
        lambda length: "a" * (length * 2),
    )

    headers = service_auth.build_service_headers()

    header_part, payload_part, signature_part = headers["X-App-Token"].split(".")
    assert _decode_token_part(header_part) == {"alg": "HS256", "typ": "JWT"}
    assert _decode_token_part(payload_part) == {
        "app": const.SERVICE_NAME,
        "iat": 1_000,
        "exp": 1_300,
        "jti": "a" * 16,
    }
    expected_signature = hmac.new(
        config.service_secret().encode(),
        f"{header_part}.{payload_part}".encode(),
        hashlib.sha256,
    ).digest()
    assert base64.b64decode(signature_part + "=" * (-len(signature_part) % 4)) == (
        expected_signature
    )
    assert headers == {
        "User-Agent": f"{const.SERVICE_NAME}@{const.APP_VERSION}",
        "Content-Type": "application/json",
        "X-App-ID": const.SERVICE_NAME,
        "X-App-Token": headers["X-App-Token"],
        "X-App-Region": "Global",
        "X-App-Version": f"v{const.APP_VERSION}",
    }


def test_service_query_preserves_common_parameters(monkeypatch) -> None:
    monkeypatch.setattr(service_auth.time, "time", lambda: 1_000)
    monkeypatch.setattr(
        service_auth.secrets,
        "token_hex",
        lambda length: "b" * (length * 2),
    )

    assert service_auth.build_service_query() == {
        "a": const.SERVICE_NAME,
        "t": 1_000,
        "n": "b" * 16,
    }
