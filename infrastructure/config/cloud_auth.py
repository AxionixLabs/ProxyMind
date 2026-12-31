# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import hashlib
import time
import typing
from pathlib import Path

from pydantic import ValidationError

from infrastructure.config.private_state import (
    check_private_state,
    write_private_state,
)
from infrastructure.platform.browser import open_browser_url
from infrastructure.platform.file_lock import FileLease
from metadata import const
from protocol.client.cloud_auth import (
    CloudAuthError,
    Credentials,
    LoginMethod,
    LoginPrompt,
    authorize,
    normalize_origin,
    renew,
    revoke,
)


def _read(path: Path) -> Credentials | None:
    """只读取指定来源的受限凭据文件。"""
    try:
        check_private_state(path)
        return Credentials.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except ValidationError:
        raise CloudAuthError("Saved sign-in data is invalid. Remove it and sign in again.") from None


class CloudAuth:
    """在用户状态目录按 HTTPS 来源隔离授权，跨终端串行轮换与退出。"""

    def __init__(self, directory: Path) -> None:
        """只记录独立的凭据目录，本地模式无需加载账号或联网。"""
        self.directory = directory

    @contextlib.asynccontextmanager
    async def _locked(self, origin: str) -> typing.AsyncIterator[Path]:
        """按来源取得跨进程租约，等待锁时保持终端可取消。"""
        path = self.directory / (hashlib.sha256(origin.encode(const.CHARSET)).hexdigest() + ".json")
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            check_private_state(self.directory, directory=True)
            deadline = time.monotonic() + 15
            while True:
                try:
                    lease = FileLease(path.with_suffix(".lock"), exclusive=True)
                    break
                except OSError as exc:
                    if not isinstance(exc, BlockingIOError) and getattr(exc, "winerror", None) != 33:
                        raise
                    if time.monotonic() >= deadline:
                        raise CloudAuthError("Another terminal is signing in. Try again shortly.") from None
                    await asyncio.sleep(0.05)
            try:
                yield path
            finally:
                lease.close()
        except OSError:
            raise CloudAuthError("Cannot access local sign-in storage. Check its permissions.") from None

    async def token(self, origin: str, *, rejected: str | None = None) -> str | None:
        """提前三十秒续期，遇到拒绝时仅轮换尚未被其他终端替换的令牌。"""
        origin = normalize_origin(origin)
        async with self._locked(origin) as path:
            pair = _read(path)
            if pair is None:
                return None
            if pair.access_token != rejected and pair.expires_at > time.time() + 30:
                return pair.access_token
            updated = await renew(origin, pair.refresh_token)
            if updated is None:
                path.unlink(missing_ok=True)
                return None
            write_private_state(path, updated.model_dump_json())
            return updated.access_token

    async def login(self, origin: str, method: LoginMethod, show: typing.Callable[[LoginPrompt], None]) -> None:
        """在当前终端执行一次交互授权，不覆盖已有凭据直至成功。"""
        origin = normalize_origin(origin)
        async with self._locked(origin) as path:
            await authorize(
                origin, method, show, open_browser_url,
                lambda pair: write_private_state(path, pair.model_dump_json()),
            )

    async def logout(self, origin: str) -> None:
        """先撤销远端登录，成功后仅删除对应来源的本机凭据。"""
        origin = normalize_origin(origin)
        async with self._locked(origin) as path:
            pair = _read(path)
            if pair is not None:
                await revoke(origin, pair.refresh_token)
                path.unlink(missing_ok=True)


if __name__ == '__main__':
    pass
