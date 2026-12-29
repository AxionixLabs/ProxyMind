# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import base64
import hashlib
import hmac
import time
import typing

import jwt
from jwt.exceptions import InvalidTokenError
from mcp.server.auth.provider import (
    TokenVerifier, AccessToken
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

    async def verify_token(self, token: str) -> typing.Optional[AccessToken]:
        """
        允许三个时间窗口：当前/上一窗口/下一窗口（各 5 分钟一档）
        目的：容忍客户端与服务端的轻微时钟偏差，避免刚切桶时校验失败
        """
        now, step_sec = int(time.time()), 300

        for ts in (now := int(time.time()), now - step_sec, now + step_sec):
            # 基于 master secret + 时间桶(bucket)派生出本窗口的临时 HS256 secret
            secret = derive_hs256_secret(self._key, ts=ts)

            try:
                # 校验 JWT 签名(HS256) + issuer/audience + exp/iss/aud 必须存在
                claims = jwt.decode(
                    token,
                    secret,
                    algorithms=["HS256"],
                    issuer=const.ISSUER,
                    audience=const.AUDIENCE,
                    options={"require": ["exp", "iss", "aud"]},
                )

                """
                将 token 映射为 MCP 的 AccessToken
                    - token: 原始 Bearer token（用于审计/透传）
                    - client_id: 你的调用方标识（自定义）
                    - scopes: 用于 required_scopes 校验
                """
                return AccessToken(
                    token=token,
                    client_id=const.CLIENT_ID,
                    scopes=claims.get("scope", "").split()
                )

            except InvalidTokenError:
                continue  # 当前窗口校验失败：继续尝试其它窗口（上一/下一）

        return None  # 三个窗口都无法校验通过：判定 token 无效


if __name__ == '__main__':
    pass
