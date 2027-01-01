# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import base64
import hashlib
import hmac
import secrets
import time
import typing

import jwt

from protocol.transport import config


def derive_hs256_secret(key: bytes, *, step_sec: int = 300, ts: int | None = None) -> str:
    """按时间窗口派生本地服务使用的 HS256 密钥。"""
    if ts is None:
        ts = int(time.time())

    bucket = ts // step_sec

    msg = str(bucket).encode(config.CHARSET)
    digest = hmac.new(key, msg, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode(config.CHARSET).rstrip("=")


def manufacture_token(
    key: bytes,
    ttl_sec: int = 3600,
    *,
    profile: typing.Literal["app", "api", "probe"] = "probe",
) -> str:
    """为一次本地 MCP 连接签发限定工具范围的短期令牌。"""
    if not key.strip():
        raise ValueError("Missing local tool service authentication key")
    if profile not in ("app", "api", "probe"):
        raise ValueError("Invalid local tool profile")
    if type(ttl_sec) is not int or not 1 <= ttl_sec <= 3600:
        raise ValueError("Invalid local token lifetime")
    now = int(time.time())
    secret = derive_hs256_secret(key, ts=now)

    payload = {
        "iss": config.ISSUER,
        "aud": config.AUDIENCE,
        "sub": "local-user",
        "scope": "profiled",
        "profile": profile,
        "iat": now,
        "exp": now + ttl_sec,
        "jti": secrets.token_urlsafe(16)
    }

    return jwt.encode(payload, secret, algorithm="HS256", headers={"kid": str(now // 300)})


if __name__ == '__main__':
    pass
