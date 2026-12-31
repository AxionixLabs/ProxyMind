# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import typing
from dataclasses import replace

from agent.adapters.protocol.native_queries import query_pages
from agent.domain.hooks import (
    DEFAULT_ADDITIONAL_CONTEXT_TOKEN_LIMIT,
    HOOK_EVENT_CONFIG_SPECS,
    CommandHookHandlerConfig,
    HookDefinitionConfig,
)
from agent.domain.mcp_authorization import McpAuthorizationStatus
from agent.ports.mcp_runtime import (
    McpConnectionState,
    McpRuntime,
    McpServiceSnapshot,
)
from agent.protocol.json_value import (
    ThawedJsonValue,
    freeze_json,
    thaw_json,
)
from protocol.transport import config as transport

if typing.TYPE_CHECKING:
    from protocol.eidos.client import (
        EidosConfig,
        EidosClient,
    )
    from protocol.schema.eidos import McpServerStatusUpdatedNotification

Payload = dict[str, ThawedJsonValue]


def hook_config(approved: tuple[HookDefinitionConfig, ...]) -> Payload:
    """将已审核的声明映射到会话层，信任仅绑定本次下发的规范化内容。"""
    if not approved:
        return {}
    state: Payload = {}
    groups: dict[str, list[ThawedJsonValue]] = {}
    path = r"C:\<session-flags>\config.toml" if os.name == "nt" else "/<session-flags>/config.toml"
    for item in approved:
        handler = item.handler
        timeout = handler.timeout_sec
        if item.event in ("SessionEnd", "Interrupt"):
            timeout = min(timeout, 3)
        spec: Payload = {"type": handler.type, "timeout": timeout}
        if handler.status_message is not None:
            spec["statusMessage"] = handler.status_message
        if isinstance(handler, CommandHookHandlerConfig):
            spec["command"] = handler.command_for_platform(os.name)
            spec["async"] = handler.run_async
        else:
            if item.event == "SessionEnd":
                raise ValueError("内核不支持 SessionEnd MCP Hook")
            spec.update(server=handler.server, tool=handler.tool, input=handler.input)
        if (
            HOOK_EVENT_CONFIG_SPECS[item.event].supports_additional_context
            and handler.additional_context_limit not in (None, DEFAULT_ADDITIONAL_CONTEXT_TOKEN_LIMIT)
        ):
            spec["additionalContextLimit"] = handler.additional_context_limit
        group: Payload = {"hooks": [spec]}
        if item.matcher:
            group["matcher"] = item.matcher
        event = re.sub(r"(?<!^)(?=[A-Z])", "_", item.event).lower()
        entries = groups.setdefault(item.event, [])
        key = f"{path}:{event}:{len(entries)}:0"
        identity = json.dumps(
            {"event_name": event, **group}, sort_keys=True, ensure_ascii=False,
            separators=(",", ":"), allow_nan=False,
        )
        state[key] = {"trusted_hash": "sha256:" + hashlib.sha256(identity.encode()).hexdigest()}
        entries.append(group)
    return {"hooks": {**groups, "state": state}}


async def verify_hooks(client: EidosClient, tid: str, config: Payload) -> None:
    """在提交输入前核对内核实际加载的声明，避免静默跳过审批或阻断规则。"""
    hooks = config.get("hooks")
    if not isinstance(hooks, dict) or not isinstance(expected := hooks.get("state"), dict):
        return
    from protocol.schema.eidos import HooksListResponse

    result = await client.request("hooks/list", {"threadId": tid}, response_model=HooksListResponse)
    actual = {
        hook.root.key: {"trusted_hash": hook.root.current_hash}
        for entry in result.data for hook in entry.hooks
        if hook.root.source.value == "sessionFlags" and hook.root.enabled
        and hook.root.trust_status.value == "trusted"
    }
    if actual != expected:
        raise RuntimeError("内核未确认全部已审核 Hook，已停止提交，请检查声明及内核版本")


def mcp_config(raw: ThawedJsonValue, selections: dict[str, bool]) -> Payload:
    """转交有效注册表，保留原始身份、显式空白名单和工具级审批策略。"""
    if not isinstance(raw, dict) or not raw:
        return {}
    servers: Payload = {}
    for name, value in raw.items():
        if not isinstance(value, dict):
            raise ValueError(f"无效 MCP 配置 {name}")
        server = {k: v for k, v in value.items() if k != "oauth"}
        if name in selections:
            server["enabled"] = selections[name]
        options = value.get("oauth")
        if isinstance(options, dict) and server.get("enabled") is not False:
            if options.get("client_metadata_url"):
                raise ValueError(f"内核不支持指定 OAuth 元数据地址 {name}")
            if "scopes" in options:
                server["scopes"] = options["scopes"]
            server["oauth"] = {k: v for k, v in options.items() if k in {"callback_port", "client_id"}}
        servers[name] = server
    return {"mcp_servers": thaw_json(freeze_json(servers, field_name="mcp_servers"))}


def with_mcp_environment(
    config: EidosConfig, extensions: Payload, *, service_token: str | None = None,
) -> EidosConfig:
    """仅向内核子进程传递启用服务显式引用的变量，禁止在启动参数里放置密钥。"""
    servers = extensions.get("mcp_servers")
    variable_name = "HELIX_MCP_TOKEN"
    if service_token is not None:
        if not service_token or config.server_url or config.env is None:
            raise ValueError("本地工具凭据只能用于本机内核")
        servers = extensions.setdefault("mcp_servers", {})
        if not isinstance(servers, dict) or any(name.casefold() == "helix" for name in servers):
            raise ValueError("The MCP server name helix is reserved for the linked service.")
    if not isinstance(servers, dict):
        return config
    env = dict(config.env or {})
    for name, server in servers.items():
        if not isinstance(server, dict) or server.get("enabled") is False:
            continue
        headers = server.get("env_http_headers")
        names = list(headers.values()) if isinstance(headers, dict) else []
        if "bearer_token_env_var" in server:
            names.append(server["bearer_token_env_var"])
        inherited = server.get("env_vars")
        if service_token and any(
            isinstance(key, str) and key.upper() == variable_name
            for key in (*names, *(inherited if isinstance(inherited, list) else []))
        ):
            raise ValueError(f"MCP 服务 {name} 引用了保留凭据")
        for variable in names:
            if not isinstance(variable, str) or not os.environ.get(variable):
                raise ValueError(f"MCP 服务 {name} 缺少认证环境变量")
            if variable in env and env[variable] != os.environ[variable]:
                raise ValueError(f"MCP 服务 {name} 的认证变量与内核环境冲突")
            env[variable] = os.environ[variable]
    if service_token is not None:
        env[variable_name] = service_token
        servers["helix"] = {
            "url": transport.BASE_URL + transport.MCP_ED,
            "bearer_token_env_var": variable_name,
            "required": True,
            "tool_timeout_sec": 1800,
        }
    return replace(config, env=env)


def project_server_status(event: McpServerStatusUpdatedNotification, menu: McpRuntime, tid: str) -> None:
    """只投影当前线程的工作区服务状态，省略可能含有认证信息的原始错误。"""
    if event.thread_id != tid or event.environment_id is not None:
        return
    states: dict[str, McpConnectionState] = {
        "starting": "starting", "ready": "ready", "failed": "failed", "cancelled": "stopped",
    }
    menu.observe_startup(event.name, states[event.status.value])


async def project_servers(
    client: EidosClient, tid: str, menu: McpRuntime, *,
    current: typing.Callable[[], bool] | None = None,
) -> None:
    """按线程分页读取连接和工具快照，状态查询失败不改变任务终态。"""
    from protocol.eidos.client import EidosError
    from protocol.schema.eidos import ListMcpServerStatusResponse

    revision = menu.connection_revision
    params: Payload = {"threadId": tid, "detail": "toolsAndAuthOnly"}
    observed: dict[str, McpServiceSnapshot] = {}
    try:
        async with asyncio.timeout(3):
            async for page in query_pages(
                lambda cursor: client.request(
                    "mcpServerStatus/list", {**params, "cursor": cursor} if cursor else params,
                    response_model=ListMcpServerStatusResponse,
                ),
                repeated=ValueError("内核返回重复 MCP 状态游标"),
            ):
                for item in page.data:
                    if item.environment_id is not None or item.plugin_id is not None:
                        continue
                    status = item.runtime_status.value if item.runtime_status else "notStarted"
                    auth = {
                        "bearerToken": McpAuthorizationStatus("bearer"),
                        "oAuth": McpAuthorizationStatus("oauth"),
                        "notLoggedIn": McpAuthorizationStatus("not_logged_in"),
                        "unsupported": McpAuthorizationStatus("unsupported"),
                    }.get(item.auth_status.value, McpAuthorizationStatus())
                    observed[item.name] = McpServiceSnapshot(
                        item.name, f"mcp__{item.name}__", True,
                        "ready" if status == "connected" else "starting" if status == "starting"
                        else "stopped" if status in {"disabled", "notStarted"} else "failed",
                        "streamable_http" if item.http_origin else "stdio",
                        tools=tuple(sorted(item.tools)), discovered=len(item.tools), authorization=auth,
                    )
    except (EidosError, TimeoutError, OSError, ValueError):
        return
    if menu.connection_revision == revision and (current is None or current()):
        menu.observe(observed)


if __name__ == '__main__':
    pass
