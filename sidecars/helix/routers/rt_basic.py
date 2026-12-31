# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import json
import signal

from fastapi import (
    APIRouter,
    Query,
    Request,
)
from fastapi.responses import Response
from starlette.background import BackgroundTask

from sidecars.helix.middlewares.mid_auth import ServiceTokenVerifier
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
async def api_healthz(
    request: Request,
    challenge: str | None = Query(None, pattern=r"^[0-9a-f]{32}$"),
) -> dict:
    """声明工具范围，客户端提供随机数时一并证明本地服务身份。"""
    health = {
        "ok": True,
        "service": const.MCP_SERVER_NAME,
        "transport": "streamable-http",
        "mcp_profiles": ["app", "api"],
    }
    if challenge is not None:
        identity: ServiceTokenVerifier = request.app.state.identity
        health.update(instance=identity.instance, proof=identity.health_proof(challenge))
    return health


async def _request_exit() -> None:
    """响应发出后在主事件循环中通知本进程关闭，保留服务清理流程。"""
    signal.raise_signal(signal.SIGINT)


@basic_router.post(path="/shutdown", include_in_schema=False)
async def api_shutdown(request: Request) -> Response:
    """只允许持有本机私有签名密钥的宿主关闭当前实例。"""
    identity: ServiceTokenVerifier = request.app.state.identity
    if not identity.allow_shutdown(request.headers.get("authorization", "")):
        return Response(status_code=403)
    return Response(status_code=202, background=BackgroundTask(_request_exit))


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
