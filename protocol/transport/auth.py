# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import base64
import hashlib
import hmac
import json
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


def build_service_headers() -> dict[str, str]:
    """构建远端服务请求使用的签名头。"""
    encode_part: typing.Callable[[bytes], str] = (
        lambda value: base64.b64encode(value).decode().rstrip("=")
    )
    now = int(time.time())
    header = {
        "alg": "HS256",
        "typ": "JWT",
    }
    payload = {
        "app": config.CLIENT_ID,
        "iat": now,
        "exp": now + 300,
        "jti": secrets.token_hex(8),
    }
    header_part = encode_part(
        json.dumps(header, separators=(",", ":")).encode()
    )
    payload_part = encode_part(
        json.dumps(payload, separators=(",", ":")).encode()
    )
    signing_input = f"{header_part}.{payload_part}".encode()
    signature = hmac.new(
        config.service_secret().encode(),
        signing_input,
        hashlib.sha256,
    ).digest()

    return {
        "User-Agent": f"{config.CLIENT_ID}@{config.CLIENT_VERSION}",
        "Content-Type": "application/json",
        "X-App-ID": config.CLIENT_ID,
        "X-App-Token": (
            f"{header_part}.{payload_part}.{encode_part(signature)}"
        ),
        "X-App-Region": "Global",
        "X-App-Version": f"v{config.CLIENT_VERSION}",
    }


def build_service_query() -> dict[str, str | int]:
    """构建远端服务请求使用的公共查询参数。"""
    return {
        "a": config.CLIENT_ID,
        "t": int(time.time()),
        "n": secrets.token_hex(8),
    }


if __name__ == '__main__':
    pass
