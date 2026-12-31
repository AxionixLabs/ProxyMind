# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import base64
import hashlib
import hmac
import secrets
import time

import jwt
from jwt.exceptions import InvalidTokenError
from mcp.server.auth.provider import (
    AccessToken,
    TokenVerifier,
)

from sidecars.helix.utilities import const


def derive_hs256_secret(key: bytes, *, step_sec: int = 300, ts: int | None = None) -> str:
    """按时间窗口派生本地服务使用的 HS256 密钥。"""
    if ts is None:
        ts = int(time.time())

    bucket = ts // step_sec

    msg = str(bucket).encode(const.CHARSET)
    digest = hmac.new(key, msg, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode(const.CHARSET).rstrip("=")


class ServiceTokenVerifier(TokenVerifier):
    """验证本地工具服务的访问令牌。"""

    def __init__(self, key: bytes) -> None:
        """只持有宿主在启动时交付的凭据。"""
        if not key.strip():
            raise ValueError("Missing local tool service authentication key")
        self._key = key
        self.instance = secrets.token_hex(16)

    def health_proof(self, challenge: str) -> str:
        """将本次探测的随机数和服务实例一起签名，避免重放旧探测结果。"""
        message = f"health:{self.instance}:{challenge}".encode("ascii")
        return hmac.digest(self._key, message, "sha256").hex()

    def allow_shutdown(self, authorization: str) -> bool:
        """只接受针对本实例的停服签名，任何 MCP 访问令牌都没有停服权限。"""
        message = f"shutdown:{self.instance}".encode("ascii")
        signature = hmac.digest(self._key, message, "sha256").hex()
        return authorization.isascii() and hmac.compare_digest(authorization, f"Bearer {signature}")

    async def verify_token(self, token: str) -> AccessToken | None:
        """核对签发时间、有效期与工具范围，将会话绑定到本次授权。"""
        try:
            # 标头只选择候选时间桶，验签后仍核对签发时间，跨桶不缩短有效期。
            bucket = jwt.get_unverified_header(token).get("kid")
            if not isinstance(bucket, str) or not 1 <= len(bucket) <= 12 or not bucket.isdecimal():
                return None
            claims = jwt.decode(
                token,
                derive_hs256_secret(self._key, ts=int(bucket) * 300),
                algorithms=["HS256"],
                issuer=const.ISSUER,
                audience=const.AUDIENCE,
                options={"require": ["exp", "iss", "aud", "iat", "sub", "scope", "profile", "jti"]},
            )
        except (InvalidTokenError, TypeError, OverflowError):
            return None
        issued, expires = claims["iat"], claims["exp"]
        profile, grant = claims["profile"], claims["jti"]
        if (
            type(issued) is not int or type(expires) is not int
            or str(issued // 300) != bucket or not 0 < expires - issued <= 3600
            or claims["sub"] != "local-user" or claims["scope"] != "profiled"
            or profile not in ("app", "api", "probe")
            or not isinstance(grant, str) or not grant.strip()
        ):
            return None
        return AccessToken(
            token=token,
            client_id=const.CLIENT_ID,
            scopes=["profiled"],
            subject=f"local-user:{profile}:{grant}",
            expires_at=expires,
            claims={"iss": const.ISSUER, "profile": profile},
        )


if __name__ == '__main__':
    pass
