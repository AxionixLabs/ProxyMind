# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""管理本机用户共享的工具服务凭据，宿主只向执行端签发短期令牌。"""

import contextlib
import os
import re
import secrets
import time
import typing
from pathlib import Path

from infrastructure.config.paths import default_state_home
from infrastructure.config.private_state import (
    check_private_state,
    write_private_state,
)
from infrastructure.errors import AppError
from infrastructure.platform.file_lock import FileLease
from infrastructure.update.zyra import is_link_or_reparse_point
from protocol.transport.auth import manufacture_token


def _read_key(path: Path) -> bytes:
    """只读取当前用户持有、格式完整且没有其他硬链接的凭据。"""
    check_private_state(path)
    info = path.lstat()
    if info.st_nlink != 1 or info.st_size != 64:
        raise AppError("Invalid tool service signing key")
    key = path.read_bytes()
    if not re.fullmatch(b"[0-9a-f]{64}", key):
        raise AppError("Invalid tool service signing key")
    return key


def _creation_lease(path: Path) -> FileLease:
    """仅首次生成时短暂串行化多个终端；后续签发不需要锁。"""
    with contextlib.suppress(FileExistsError):
        path.touch(mode=0o600, exist_ok=False)
    check_private_state(path)
    deadline = time.monotonic() + 2
    while True:
        try:
            return FileLease(path, exclusive=True)
        except OSError as error:
            if not isinstance(error, BlockingIOError) and getattr(error, "winerror", None) != 33:
                raise
            if time.monotonic() >= deadline:
                raise AppError("Tool service signing key initialization timed out") from None
            time.sleep(0.02)


def signing_key() -> bytes:
    """首次使用时在用户默认状态目录创建密钥，不接受工作区的配置路径重定向。"""
    root = default_state_home(environment={})
    if not root.is_absolute():
        raise AppError("Unsafe tool service state directory")
    try:
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        if is_link_or_reparse_point(root) or (
            os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o022)
        ):
            raise AppError("Unsafe tool service state directory")
        directory = root / "tool-service"
        directory.mkdir(mode=0o700, exist_ok=True)
        check_private_state(directory, directory=True)
        path = directory / "signing.key"
        with contextlib.suppress(FileNotFoundError):
            return _read_key(path)
        with contextlib.closing(_creation_lease(path.with_suffix(".lock"))):
            try:
                return _read_key(path)
            except FileNotFoundError:
                write_private_state(path, secrets.token_hex(32))
                return _read_key(path)
    except OSError:
        raise AppError("Cannot access private tool service credentials. Check their permissions.") from None


def issue_tool_token(
    profile: typing.Literal["app", "api", "probe"],
    *,
    ttl_sec: int = 3600,
) -> str:
    """只在实际建立本地工具连接时读取密钥并签发受限令牌。"""
    return manufacture_token(signing_key(), ttl_sec=ttl_sec, profile=profile)


if __name__ == '__main__':
    pass
