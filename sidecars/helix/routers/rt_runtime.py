# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

from fastapi import APIRouter

from sidecars.helix.utilities.runtime.exec_env import exec_env

runtime_router = APIRouter(tags=["Runtime"])


@runtime_router.get(path="/api/runtime/exec-env", include_in_schema=False)
async def api_exec_env() -> dict:
    """返回工具服务进程可用的执行环境信息。"""
    return {
        "ok": True,
        "data": exec_env()
    }


if __name__ == '__main__':
    pass
