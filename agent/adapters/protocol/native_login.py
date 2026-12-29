# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import json
import math
import re
import typing
import uuid
from dataclasses import (
    dataclass,
    replace,
)
from pathlib import Path
from urllib.parse import urlsplit

from agent.adapters.protocol.native_config import NativeRuntime
from agent.domain.mcp_oauth import (
    McpMetadataClient,
    McpOAuthError,
    McpOAuthLoginRequest,
    McpOAuthTarget,
    McpRegisteredClient,
)
from agent.ports.mcp_oauth import McpOAuthPresenter
from agent.protocol.json_value import ThawedJsonValue

if typing.TYPE_CHECKING:
    from agent_runtime import AgentRuntimeConfig, AsyncAgentRuntimeClient, ReceiptStore


@dataclass(frozen=True, slots=True)
class NativeMcpLogin:
    """独立管理连接只注册指定 HTTP 服务，登录交换与凭据保存归内核。"""

    runtime: NativeRuntime
    cwd: Path
    open_browser: typing.Callable[[str], typing.Awaitable[bool]]

    async def _configure(self, request: McpOAuthLoginRequest, store: ReceiptStore) -> AgentRuntimeConfig:
        """只向管理连接提供当前服务和必要的环境变量。"""
        name = request.target.config_key
        url = request.target.server_url
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or urlsplit(url).query:
            raise McpOAuthError("configuration_conflict")
        if isinstance(request.registration, McpMetadataClient):
            raise McpOAuthError("configuration_conflict")
        config = await self.runtime.configure(str(self.cwd), {}, store, operation="management")
        prefix = f"mcp_servers.{name}."
        flags = [*config.config_overrides, prefix + "url=" + json.dumps(url)]
        if isinstance(request.registration, McpRegisteredClient):
            flags.append(prefix + "oauth.client_id=" + json.dumps(request.registration.client_id))
        if request.callback_port:
            flags.append(prefix + f"oauth.callback_port={request.callback_port}")
        env = dict(config.env or {})
        for header, value in request.headers:
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", header):
                raise McpOAuthError("configuration_conflict")
            key = "MCP_HEADER_" + uuid.uuid4().hex
            env[key] = value
            flags.append(prefix + f'env_http_headers.{header}="{key}"')
        config = replace(config, env=env, config_overrides=tuple(flags))
        return config

    async def logout(self, target: McpOAuthTarget) -> bool:
        """删除内核保存的本地凭据，保留服务端授权和显式请求头。"""
        from agent_runtime import AgentRuntimeError, AsyncAgentRuntimeClient, ReceiptStore
        from agent_runtime.generated.v2_all import McpServerOauthLogoutResponse

        try:
            with ReceiptStore() as store:
                config = await self._configure(McpOAuthLoginRequest(target), store)
                async with asyncio.timeout(30), AsyncAgentRuntimeClient(config) as client:
                    await client.initialize()
                    result = await client.request(
                        "mcpServer/oauth/logout", {"name": target.config_key},
                        response_model=McpServerOauthLogoutResponse,
                    )
                    return result.removed
        except TimeoutError:
            raise McpOAuthError("timeout") from None
        except (AgentRuntimeError, OSError, ValueError):
            raise McpOAuthError("oauth_unavailable") from None

    async def _completion(self, client: AsyncAgentRuntimeClient, name: str, login_id: str) -> None:
        """只接收与当前服务和登录标识匹配的完成通知。"""
        from agent_runtime.generated.v2_all import McpServerOauthLoginCompletedNotification

        while True:
            event = (await client.next_notification()).payload
            if isinstance(event, McpServerOauthLoginCompletedNotification):
                if event.name == name and event.login_id == login_id:
                    if not event.success:
                        raise McpOAuthError("authorization_denied")
                    return

    async def _manual(
        self, client: AsyncAgentRuntimeClient, name: str, login_id: str, presenter: McpOAuthPresenter,
    ) -> None:
        """回环请求和粘贴共用同一次登录，任一终态都释放终端。"""
        from agent_runtime.generated.v2_all import McpServerOauthCallbackResponse

        completion = asyncio.create_task(self._completion(client, name, login_id))
        reader = asyncio.create_task(presenter.read_callback())
        try:
            done, _ = await asyncio.wait((completion, reader), return_when=asyncio.FIRST_COMPLETED)
            if completion not in done:
                await client.request(
                    "mcpServer/oauth/callback", {"loginId": login_id, "callbackUrl": reader.result()},
                    response_model=McpServerOauthCallbackResponse,
                )
            await completion
        finally:
            reader.cancel()
            completion.cancel()
            await asyncio.gather(reader, completion, return_exceptions=True)

    async def login(
        self, request: McpOAuthLoginRequest, presenter: McpOAuthPresenter, *, manual: bool = False,
    ) -> None:
        """选择浏览器或隐藏粘贴方式，凭据交换由内核完成。"""
        from agent_runtime import AgentRuntimeError, AsyncAgentRuntimeClient, ReceiptStore
        from agent_runtime.generated.v2_all import McpServerOauthLoginResponse

        name = request.target.config_key
        with ReceiptStore() as store:
            config = await self._configure(request, store)
            params: dict[str, ThawedJsonValue] = {"name": name, "timeoutSecs": math.ceil(request.timeout_sec)}
            if request.scopes is not None:
                params["scopes"] = list(request.scopes)
            try:
                async with asyncio.timeout(request.timeout_sec), AsyncAgentRuntimeClient(config) as client:
                    await client.initialize()
                    reply = await client.request("mcpServer/oauth/login", params, response_model=McpServerOauthLoginResponse)
                    target = urlsplit(reply.authorization_url)
                    if not reply.login_id or target.scheme not in {"http", "https"} or not target.hostname or target.username:
                        raise McpOAuthError("invalid_response")
                    presenter.authorization_url(reply.authorization_url)
                    if manual:
                        await self._manual(client, name, reply.login_id, presenter)
                        return
                    if not await self.open_browser(reply.authorization_url):
                        presenter.browser_unavailable()
                    await self._completion(client, name, reply.login_id)
            except TimeoutError:
                raise McpOAuthError("timeout") from None
            except (AgentRuntimeError, OSError, ValueError):
                raise McpOAuthError("oauth_unavailable") from None


if __name__ == '__main__':
    pass
