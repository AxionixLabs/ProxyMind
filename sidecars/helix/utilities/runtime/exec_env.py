# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import shutil
import typing
from functools import lru_cache


class EnvironmentCapability(typing.TypedDict):
    """描述工具服务对客户端公开的单项能力。"""

    available: bool
    command: str | None
    executable: str | None
    path: str | None
    version: str | None
    source: str | None


class EnvironmentProvider(typing.TypedDict):
    """描述工具服务提供方的固定环境协议结构。"""

    tools: dict[str, EnvironmentCapability]
    extensions: dict[str, typing.Any]


@lru_cache(maxsize=1)
def _cached_exec_env() -> EnvironmentProvider:
    """返回缓存的工具服务环境信息。"""
    return EnvironmentProvider(
        tools={
            name: tool_bin(name)
            for name in ("adb", "k6", "ffmpeg", "ffprobe", "framix", "memrix")
        },
        extensions={},
    )


def exec_env() -> EnvironmentProvider:
    """返回工具服务环境信息。"""
    return _cached_exec_env()


def tool_bin(command: str) -> EnvironmentCapability:
    """返回单个命令行工具的可用性信息。"""
    executable = shutil.which(command)
    return EnvironmentCapability(
        available=executable is not None,
        command=command,
        executable=executable,
        path=executable,
        version=None,
        source="provider" if executable else "missing",
    )


if __name__ == '__main__':
    pass
