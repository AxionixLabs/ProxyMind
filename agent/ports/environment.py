# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import dataclass


class EnvironmentSwitchError(RuntimeError):
    """可直接展示给操作员的连接或授权失败，不包含凭据和原始响应。"""


@dataclass(frozen=True, slots=True, repr=False)
class SignInPrompt:
    """一次授权期间临时展示的链接和可选设备码。"""

    url: str
    code: str = ""


@dataclass(frozen=True, slots=True)
class EnvironmentChoice:
    """一次连接使用的执行位置和偏好设置中的服务来源，仅持久化执行位置。"""

    remote: bool
    server_url: str


@dataclass(frozen=True, slots=True)
class SignInRequired:
    """会话未取得可用凭据时返回的登录目标，供终端展示并选择授权方式。"""

    origin: str


LoginMethod = typing.Literal["browser", "device"]
ShowPrompt = typing.Callable[[SignInPrompt | None], None]


class EnvironmentAccess(typing.Protocol):
    """由用户级存储适配器实现，项目配置无权选择服务器或获取登录凭据。"""

    def load(self) -> EnvironmentChoice:
        """合并已保存的执行位置和当前生效的服务域名。"""
        ...

    def save(self, choice: EnvironmentChoice) -> None:
        """原子保存已通过握手的环境选择。"""
        ...

    async def authorize(self, origin: str, method: LoginMethod | None, show: ShowPrompt) -> bool:
        """检查或获取该来源的凭据，返回假表示需要交互登录。"""
        ...

    async def revoke(self, origin: str) -> None:
        """撤销该来源的登录状态。"""
        ...


class ExecutionEnvironment(typing.Protocol):
    """由交互会话拥有，界面仅在空闲时请求切换，不直接操作令牌或内核。"""

    @property
    def remote(self) -> bool:
        """当前会话是否在服务器执行。"""
        ...

    @property
    def server_url(self) -> str | None:
        """最近一次成功选择的 HTTPS 来源。"""
        ...

    async def connect(
        self, method: LoginMethod | None, on_prompt: ShowPrompt, *, restore: bool,
    ) -> SignInRequired | None:
        """启动时登录后恢复执行位置，显式选择 Cloud 时先验证连接。空值表示已完成。"""
        ...

    async def switch_local(self) -> None:
        """回到本机执行，保留已有授权。"""
        ...

    async def sign_out(self) -> None:
        """撤销当前来源的登录并回到本机执行。"""
        ...


if __name__ == '__main__':
    pass
