# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from dataclasses import dataclass
from pathlib import Path

from agent.ports.mcp_runtime import McpConfigReader
from agent.protocol.json_value import ThawedJsonValue
from metadata import const
from protocol.transport.endpoints import service_endpoints

_CLOUD_GROUPS = {
    "perf_engine": ("perf_cloud_start", "perf_cloud_status", "perf_cloud_result", "perf_cloud_cancel"),
    "sandbox_cloud": ("sandbox_cloud_start", "sandbox_cloud_status", "sandbox_cloud_terminate"),
}


class McpConfigError(ValueError):
    """表示外部 MCP 配置无法解析。"""


def effective_servers(config: dict[str, ThawedJsonValue]) -> dict[str, ThawedJsonValue]:
    """仅为显式启用的工具组生成远程 MCP 声明，宿主不接触工具调用或凭据正文。"""
    raw = config.get("mcp_servers", {})
    if not isinstance(raw, dict):
        raise McpConfigError("mcp_servers 必须是服务配置表")
    hosted = config.get("hosted_tools")
    groups = hosted.get("groups") if isinstance(hosted, dict) else None
    if not isinstance(groups, dict):
        return raw
    tools = [tool for key, names in _CLOUD_GROUPS.items() if groups.get(key) is True for tool in names]
    if not tools:
        return raw
    if "cloud" in raw:
        raise McpConfigError("MCP 服务名 cloud 与已启用的云工具冲突")
    domain = service_endpoints.credential_origin(config.get("service"))
    return {
        **raw,
        "cloud": {
            "url": f"{domain}/mcp",
            "bearer_token_env_var": f"{const.APP_NAME.upper()}_CLOUD_TOKEN",
            "enabled_tools": tools,
            "tools": {
                name: {"approval_mode": "prompt"}
                for name in tools if name.endswith(("_start", "_cancel", "_terminate"))
            },
        },
    }


@dataclass(frozen=True, slots=True)
class McpSettings:
    """让内核和菜单读取同一份有效服务列表，派生项不回写用户配置。"""

    config: McpConfigReader

    @property
    def workspace(self) -> Path:
        """返回配置所在的工作区。"""
        return self.config.workspace

    def load(self) -> dict[str, ThawedJsonValue]:
        """每轮重新从当前配置生成服务声明。"""
        return {"mcp_servers": effective_servers(self.config.load())}


if __name__ == '__main__':
    pass
