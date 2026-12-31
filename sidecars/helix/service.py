# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

"""管理本地工具服务的启动、路由注册和关闭。"""

import contextlib
import os
import typing

from sidecars.helix.mcp_core.core_cli import ServiceCommandLine
from sidecars.helix.utilities import const


def main() -> None:
    """解析启动参数并运行本地工具服务。"""
    # 初始化工具模块前取走凭据，避免其子进程继承。
    key = os.environ.get("HELIX_MCP_AUTH_KEY", "")
    if "HELIX_MCP_AUTH_KEY" in os.environ:
        del os.environ["HELIX_MCP_AUTH_KEY"]
    log_level = ServiceCommandLine().parse_args().level
    if not key.strip():
        raise SystemExit("Start the local tool service from the client")
    run_service(log_level, key.encode(const.CHARSET))


def run_service(log_level: str, key: bytes) -> None:
    """使用宿主交付的凭据初始化工具、路由及监听器。"""
    import uvicorn
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    from loguru import logger
    from mcp.server.auth.settings import AuthSettings
    from pydantic import AnyHttpUrl

    from sidecars.helix.mcp_hub.hub_manage import DeviceManage
    from sidecars.helix.middlewares import register_middlewares
    from sidecars.helix.middlewares.mid_auth import ServiceTokenVerifier
    from sidecars.helix.register import (
        ProfiledMCP,
        register_all_tools,
    )
    from sidecars.helix.routers import register_routers
    from sidecars.helix.utilities.paths import resource_path
    from sidecars.helix.utilities.runtime import (
        Active,
        Idle,
        app_ctx,
    )

    verifier = ServiceTokenVerifier(key)
    mcp = ProfiledMCP(
        name=const.MCP_SERVER_NAME,
        website_url=const.APP_URL,
        host="127.0.0.1",
        port=3333,
        log_level=log_level,
        json_response=True,
        token_verifier=verifier,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(const.ISSUER),
            resource_server_url=AnyHttpUrl(const.RS_URL),
            required_scopes=["profiled"]
        )
    )

    idle = Idle(ttl_sec=const.IDLE_TTL_SEC)

    @contextlib.asynccontextmanager
    async def lifespan(web_app: FastAPI) -> typing.AsyncGenerator[None, None]:
        """挂载工具和静态资源，在应用退出时关闭空闲监控及会话管理器。"""
        logger.debug("mounting MCP and static assets")
        web_app.mount(
            path=const.MCP_MOUNT, app=mcp.streamable_http_app()
        )
        # 异常退出或凭据到期后客户端可能无法发送 DELETE，回收遗留会话。
        mcp.session_manager.session_idle_timeout = 3600
        directory = resource_path("web", "static")
        web_app.mount(
            path="/static", app=StaticFiles(directory=directory)
        )

        web_app.state.idle = idle
        web_app.state.ctx = app_ctx

        logger.debug("session manager and idle loop starting")
        async with mcp.session_manager.run():
            await idle.start_idle()
            try:
                logger.info("runtime ready")
                yield
            finally:
                logger.info("runtime shutting down")
                await idle.close_idle()

    Active.active(log_level)
    logger.info(f"boot begin level={log_level} host=127.0.0.1 port=3333")

    register_all_tools(mcp, DeviceManage(), idle, app_ctx)
    logger.info("tools registered, web app starting")

    app: FastAPI = FastAPI(lifespan=lifespan)
    app.state.identity = verifier
    register_middlewares(app)
    register_routers(app)

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=3333,
        log_level=log_level.lower()
    )


if __name__ == "__main__":
    main()
