# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from metadata import const

CHARSET            = const.CHARSET
CLIENT_ID          = const.SERVICE_NAME

BASE_URL = r"http://127.0.0.1:3333"
MCP_ED   = r"/tools/mcp"
MCP_SERVER_NAME = "tool-service"

ISSUER   = r"https://auth.tools.local/issuer"
AUDIENCE = r"tool-service-mcp"

KEEPALIVE_SEC         = 300.0
KEEPALIVE_TIMEOUT_SEC = 3.0


if __name__ == '__main__':
    pass
