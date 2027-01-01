# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import json
from pathlib import Path

from agent.ports.environment import (
    EnvironmentChoice,
    EnvironmentSwitchError,
    LoginMethod,
    ShowPrompt,
    SignInPrompt,
)
from infrastructure.config.cloud_auth import CloudAuth
from infrastructure.config.private_state import write_private_state
from infrastructure.config.session import ConfigSession
from metadata import const
from protocol.client.cloud_auth import (
    CloudAuthError,
    normalize_origin,
)
from protocol.transport import config


class EnvironmentSettings:
    """仅在用户状态根目录保存终端选择，授权凭据与普通配置分开。"""

    def __init__(self, directory: Path, config_session: ConfigSession) -> None:
        """绑定用户私有状态目录，不读取工作区提供的服务地址。"""
        self._config = config_session
        self.path = directory / "environment.json"
        self._auth = CloudAuth(directory / "cloud-auth")

    def load(self) -> EnvironmentChoice:
        """缺省在本机运行，损坏的选择不得触发静默的执行位置变更。"""
        try:
            data = json.loads(self.path.read_text(encoding=const.CHARSET))
            if not isinstance(data, dict) or not isinstance(data.get("remote"), bool):
                raise TypeError
            remote = data["remote"]
        except FileNotFoundError:
            remote = False
        except (OSError, TypeError, ValueError, RecursionError):
            raise EnvironmentSwitchError(
                f"Cannot restore the execution environment. Check {self.path} before starting the terminal."
            ) from None

        try:
            domain = self._config.load()["service"]["domain"]
            origin = normalize_origin(domain or config.DOMAIN)
        except (OSError, ValueError, CloudAuthError):
            raise EnvironmentSwitchError(
                "Check Service in Preferences. Use Built-in or an HTTPS domain without a path or credentials."
            ) from None
        return EnvironmentChoice(remote, origin)

    def save(self, choice: EnvironmentChoice) -> None:
        """先写同目录临时文件，替换失败时保留此前的选择。"""
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_private_state(self.path, json.dumps({"remote": choice.remote}))
        except OSError:
            raise EnvironmentSwitchError("Cannot save the environment. Check your state directory.") from None

    async def authorize(self, origin: str, method: LoginMethod | None, show: ShowPrompt) -> bool:
        """探测已有登录或按用户选择发起交互授权。"""
        try:
            if method is None:
                return bool(await self._auth.token(origin))
            await self._auth.login(origin, method, lambda item: show(SignInPrompt(item.url, item.code)))
            return True
        except CloudAuthError as error:
            raise EnvironmentSwitchError(str(error)) from None

    async def token(self, origin: str, rejected: str | None) -> str:
        """每次握手前取得当前访问令牌，失效时要求重新登录。"""
        try:
            token = await self._auth.token(origin, rejected=rejected)
        except CloudAuthError as error:
            raise EnvironmentSwitchError(str(error)) from None
        if not token:
            raise EnvironmentSwitchError("Cloud sign-in expired. Open /env to sign in again.")
        return token

    async def revoke(self, origin: str) -> None:
        """撤销当前来源的令牌并清理凭据。"""
        try:
            await self._auth.logout(origin)
        except CloudAuthError as error:
            raise EnvironmentSwitchError(str(error)) from None


if __name__ == '__main__':
    pass
