# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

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
    McpRegisteredClient,
)
from agent.ports.mcp_oauth import McpOAuthPresenter
from agent.protocol.json_value import ThawedJsonValue


@dataclass(frozen=True, slots=True)
class NativeMcpLogin:
    """独立管理连接只注册指定 HTTP 服务，登录交换与凭据保存归内核。"""

    runtime: NativeRuntime
    cwd: Path
    open_browser: typing.Callable[[str], typing.Awaitable[bool]]

    async def login(self, request: McpOAuthLoginRequest, presenter: McpOAuthPresenter) -> None:
        """核对服务及登录标识，忽略其他连接产生的完成事件。"""
        from agent_runtime import (
            AgentRuntimeError,
            AsyncAgentRuntimeClient,
            ReceiptStore,
        )
        from agent_runtime.generated.v2_all import (
            McpServerOauthLoginCompletedNotification,
            McpServerOauthLoginResponse,
        )

        name = request.target.config_key
        url = request.target.server_url
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or urlsplit(url).query:
            raise McpOAuthError("configuration_conflict")
        if isinstance(request.registration, McpMetadataClient):
            raise McpOAuthError("configuration_conflict")
        with ReceiptStore() as store:
            config = self.runtime.configure(str(self.cwd), {}, store, operation="management")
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
                    if not await self.open_browser(reply.authorization_url):
                        presenter.browser_unavailable()
                    while True:
                        event = (await client.next_notification()).payload
                        if isinstance(event, McpServerOauthLoginCompletedNotification):
                            if event.name == name and event.login_id == reply.login_id:
                                if not event.success:
                                    raise McpOAuthError("authorization_denied")
                                return
            except TimeoutError:
                raise McpOAuthError("timeout") from None
            except (AgentRuntimeError, OSError, ValueError):
                raise McpOAuthError("oauth_unavailable") from None


if __name__ == '__main__':
    pass
