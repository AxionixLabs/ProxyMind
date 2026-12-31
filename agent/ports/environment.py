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
    """保存执行位置与最近一次选定的服务来源，不含身份凭据。"""

    remote: bool = False
    server_url: str | None = None


LoginMethod = typing.Literal["browser", "device"]
ShowPrompt = typing.Callable[[SignInPrompt | None], None]


class EnvironmentAccess(typing.Protocol):
    """由用户级存储适配器实现，项目配置无权选择服务器或获取登录凭据。"""

    def load(self) -> EnvironmentChoice:
        """读取已确认的执行环境。"""
        ...

    def save(self, choice: EnvironmentChoice) -> None:
        """原子保存已通过握手的环境选择。"""
        ...

    async def authorize(self, url: str, method: LoginMethod | None, show: ShowPrompt) -> str | None:
        """仅向调用者返回确认过的来源，空值表示需要交互登录。"""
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

    async def restore(self) -> None:
        """首次展示前恢复选择，非交互入口不调用。"""
        ...

    async def switch_local(self) -> None:
        """回到本机执行，保留已有授权。"""
        ...

    async def switch_cloud(self, server_url: str, method: LoginMethod | None, on_prompt: ShowPrompt) -> bool:
        """回调空值表示授权就绪、等待内核。返回假表示需要交互登录。"""
        ...

    async def sign_out(self) -> None:
        """撤销当前来源的登录并回到本机执行。"""
        ...


if __name__ == '__main__':
    pass
