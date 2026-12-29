# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import json

from fastapi import APIRouter
from fastapi.responses import Response

from sidecars.helix.utilities import const
from sidecars.helix.utilities.paths import resource_path
from .page import render_page

basic_router = APIRouter(tags=["Basic"])


@basic_router.get(path="/", include_in_schema=False)
async def api_root() -> Response:
    """返回运行时工作台页面。"""
    return render_page("index.html")


@basic_router.get(path="/static/site.webmanifest", include_in_schema=False)
async def web_manifest() -> Response:
    """使用与工作台相同的显示名生成应用清单。"""
    template = resource_path("web", "static", "site.webmanifest")
    manifest = json.loads(template.read_text(encoding=const.CHARSET))
    manifest.update(name=const.APP_DESC, short_name=const.APP_DESC)
    return Response(json.dumps(manifest, ensure_ascii=False), media_type="application/manifest+json")


@basic_router.get(path="/ready", include_in_schema=False)
async def api_ready() -> dict:
    """
    返回服务就绪状态。

    请求参数:
        无。

    返回:
        {
          "ready": true
        }
    """
    return {
        "ready": True
    }


@basic_router.get(path="/healthz", include_in_schema=False)
async def api_healthz() -> dict:
    """
    返回健康检查信息。

    请求参数:
        无。

    返回:
        {
          "ok": true,
          "service": "<service> mcp",
          "transport": "streamable-http"
        }
    """
    return {
        "ok": True,
        "service": const.MCP_SERVER_NAME,
        "transport": "streamable-http"
    }


@basic_router.get(path="/version", include_in_schema=False)
async def api_version() -> dict:
    """
    返回服务版本信息。

    请求参数:
        无。

    返回:
        {
          "ok": true,
          "service": "<service> mcp",
          "version": "<version>"
        }
    """
    return {
        "ok": True,
        "service": const.MCP_SERVER_NAME,
        "version": const.APP_VERSION
    }


if __name__ == '__main__':
    pass
