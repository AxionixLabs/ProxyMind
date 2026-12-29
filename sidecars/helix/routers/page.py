# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import html

from fastapi.responses import Response

from sidecars.helix.utilities import const
from sidecars.helix.utilities.paths import resource_path


def render_page(name: str) -> Response:
    """将服务显示名写入 HTML 文本和属性，脚本只使用版本号。"""
    path = resource_path("web", name)
    content = path.read_text(encoding=const.CHARSET, errors="replace")
    content = content.replace("__APP_VERSION__", const.APP_VERSION)
    content = content.replace("__APP_DESC__", html.escape(const.APP_DESC))
    return Response(content, media_type="text/html; charset=utf-8")


if __name__ == '__main__':
    pass
