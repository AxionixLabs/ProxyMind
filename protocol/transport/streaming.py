# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import httpx


async def cap_response(response: httpx.Response) -> None:
    """捕获失败响应体，便于后续调试。"""
    if response.status_code >= 400:
        try:
            response.extensions["error_body"] = await response.aread()
        except httpx.HTTPError:
            response.extensions["error_body"] = b""


if __name__ == '__main__':
    pass
