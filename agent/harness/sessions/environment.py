# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing

from agent.ports.environment import (
    EnvironmentAccess,
    EnvironmentChoice,
    EnvironmentSwitchError,
    LoginMethod,
    ShowPrompt,
    SignInRequired,
)


class ActivateEnvironment(typing.Protocol):
    """组合根提供的内核切换事务，显式选择需先验证连接再提交，恢复仅绑定目标。"""

    async def __call__(self, choice: EnvironmentChoice, *, restore: bool) -> None:
        """准备连接和历史存储，在会话切换提交点一起发布。"""
        ...


class EnvironmentSession:
    """串行化当前终端的登录、执行位置切换和退出，保留最近成功的服务地址。"""

    def __init__(self, access: EnvironmentAccess, activate: ActivateEnvironment) -> None:
        """初始化为本机执行，只有交互式终端会请求恢复。"""
        self._access = access
        self._activate = activate
        self._choice: EnvironmentChoice | None = None
        self._lock = asyncio.Lock()

    @property
    def remote(self) -> bool:
        """当前会话是否绑定远端。"""
        return self._choice is not None and self._choice.remote

    @property
    def server_url(self) -> str | None:
        """返回已规范化的服务器地址，不携带任何凭据。"""
        return self._choice.server_url if self._choice is not None else None

    async def connect(
        self, method: LoginMethod | None, on_prompt: ShowPrompt, *, restore: bool,
    ) -> SignInRequired | None:
        """先检查本次服务来源的登录，再恢复原位置或显式切换到云端。"""
        async with self._lock:
            saved = self._access.load()
            origin = saved.server_url
            if not await self._access.authorize(origin, method, on_prompt):
                return SignInRequired(origin)
            if restore:
                if saved.remote:
                    await self._activate(saved, restore=True)
                self._choice = saved
                return None

            on_prompt(None)
            choice = EnvironmentChoice(True, origin)
            try:
                await self._activate(choice, restore=False)
            except EnvironmentSwitchError:
                # 服务器撤销后，本地未过期的令牌可能直到第一次握手才被拒绝。
                if method is None and not await self._access.authorize(origin, None, on_prompt):
                    return SignInRequired(origin)
                raise
            self._choice = choice
            return None

    async def switch_local(self) -> None:
        """仅更换执行位置，保留以后可复用的授权。"""
        async with self._lock:
            if self.remote:
                await self._local()

    async def _local(self) -> None:
        """在切换锁内发布本机执行位置。"""
        if self._choice is None:
            return
        choice = EnvironmentChoice(False, self._choice.server_url)
        await self._activate(choice, restore=False)
        self._choice = choice

    async def sign_out(self) -> None:
        """成功撤销登录后断开当前来源的连接。"""
        async with self._lock:
            if self.server_url:
                await self._access.revoke(self.server_url)
                if self.remote:
                    await self._local()


if __name__ == '__main__':
    pass
