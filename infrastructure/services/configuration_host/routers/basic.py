# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import json

from fastapi import APIRouter
from fastapi.responses import Response

from metadata import const
from ..page import (
    asset_root,
    render_page,
)

basic_router = APIRouter(tags=["Configuration"])


@basic_router.get(path="/", include_in_schema=False)
async def api_root() -> Response:
    """返回配置服务首页。"""
    return render_page("index.html")


@basic_router.get(path="/static/site.webmanifest", include_in_schema=False)
async def web_manifest() -> Response:
    """按当前产品名返回可安装页面清单。"""
    template = asset_root() / "static" / "site.webmanifest"
    manifest = json.loads(template.read_text(encoding=const.CHARSET))
    manifest.update(name=const.APP_DESC, short_name=const.APP_DESC)
    return Response(
        json.dumps(manifest, ensure_ascii=False),
        media_type="application/manifest+json",
    )


@basic_router.get(path="/ready", include_in_schema=False)
async def api_ready() -> dict[str, bool]:
    """返回配置服务就绪状态。"""
    return {"ready": True}


@basic_router.get(path="/healthz", include_in_schema=False)
async def api_healthz() -> dict[str, str | bool]:
    """返回配置服务健康状态。"""
    return {
        "ok": True,
        "service": "configuration",
        "transport": "http"
    }


@basic_router.get(path="/version", include_in_schema=False)
async def api_version() -> dict[str, str | bool]:
    """返回配置服务版本信息。"""
    return {
        "ok": True,
        "service": "configuration",
        "version": const.APP_VERSION
    }


if __name__ == '__main__':
    pass
