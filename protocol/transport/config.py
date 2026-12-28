# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import os

from metadata import const

CHARSET            = const.CHARSET
CLIENT_NAME        = const.APP_NAME
CLIENT_DESCRIPTION = const.SERVICE_NAME
CLIENT_VERSION     = const.APP_VERSION
CLIENT_PUBLISHER   = const.PUBLISHER

BASE_URL = r"http://127.0.0.1:3333"
MCP_ED   = r"/helix/mcp"

MASTER   = r"7zUyfFya8Av0_ixhxKgLeGfVkKF0xy5qQw9pGnEobEZx6kgjKmrUVHiUvdlibNKwybf_H1vRt7_-2PfMLmtACA%"
ISSUER   = r"https://auth.helix.local/issuer"
AUDIENCE = r"helix-mcp-api"


DOMAIN = r"https://api.appserverx.com"

KEEPALIVE_SEC         = 300.0
KEEPALIVE_TIMEOUT_SEC = 3.0

PUBLIC_KEY: bytes = b"""
-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA8xbL4fLFhG4cj0hpoPVS
3nd9bNgIyvUO3I2yNzY/Rq29idRPOgDfbaGQZuCjiPNAidS9+7HwqLXUqV7+OMKW
ACQ+wHGgjpeFF9ZqG6WvHEWZgors8RAppL9kUEs9v5BoO0COD1Hm86TZWI8J46sL
Ebw2XAVKM6SKeTlITZEvINufS7biPBwO3dAIY7dB6x2upiBEQFdI2XZMV3GSLZ6W
EkE6ZWS3oMID84lFzUPIXxRxA59rlAKZ+fSCJxvg4HxeeR7nkTi0HCdF6h7VtPV5
RJGiJMXLK0kZ4Q2G7uA1ORJNa5E9n534nhFquHbjF6WJ07GTz8Y1tmYqdovQ1dtP
cwIDAQAB
-----END PUBLIC KEY-----
"""


def agent_client_token() -> str:
    """从部署配置读取订阅凭据，缺失时停止联网。"""
    token = os.environ.get("AGENT_CLIENT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("AGENT_CLIENT_TOKEN is required for subscriptions")
    return token


def service_secret() -> str:
    """获取当前应用的远端请求签名凭据。"""
    secret = os.environ.get("RUNTIME_SERVICE_SECRET", "").strip()
    if not secret:
        raise RuntimeError("RUNTIME_SERVICE_SECRET is required for signed requests")
    return secret


if __name__ == '__main__':
    pass
