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
        self._choice = EnvironmentChoice()
        self._lock = asyncio.Lock()

    @property
    def remote(self) -> bool:
        """当前会话是否绑定远端。"""
        return self._choice.remote

    @property
    def server_url(self) -> str | None:
        """返回已规范化的服务器地址，不携带任何凭据。"""
        return self._choice.server_url

    async def restore(self) -> None:
        """在首次加载工作区之前恢复目标，登录已失效也不自动回退本机。"""
        async with self._lock:
            choice = self._access.load()
            if choice.remote:
                await self._activate(choice, restore=True)
            self._choice = choice

    async def switch_cloud(self, server_url: str, method: LoginMethod | None, on_prompt: ShowPrompt) -> bool:
        """先复用或申请登录凭据，再验证服务器协议并切换会话。"""
        async with self._lock:
            origin = await self._access.authorize(server_url, method, on_prompt)
            if origin is None:
                return False
            on_prompt(None)
            choice = EnvironmentChoice(True, origin)
            try:
                await self._activate(choice, restore=False)
            except EnvironmentSwitchError:
                # 服务器撤销后，本地未过期的令牌可能直到第一次握手才被拒绝。
                if method is None and await self._access.authorize(origin, None, on_prompt) is None:
                    return False
                raise
            self._choice = choice
            return True

    async def switch_local(self) -> None:
        """仅更换执行位置，保留以后可复用的授权。"""
        async with self._lock:
            if self.remote:
                await self._local()

    async def _local(self) -> None:
        """在切换锁内发布本机执行位置。"""
        choice = EnvironmentChoice(False, self.server_url)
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
