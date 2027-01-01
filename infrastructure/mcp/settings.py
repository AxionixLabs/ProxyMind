# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from dataclasses import dataclass
from pathlib import Path

from agent.ports.mcp_runtime import McpConfigReader
from agent.protocol.json_value import ThawedJsonValue


class McpConfigError(ValueError):
    """表示外部 MCP 配置无法解析。"""


def effective_servers(config: dict[str, ThawedJsonValue]) -> dict[str, ThawedJsonValue]:
    """只返回配置中显式声明的 MCP 服务。"""
    raw = config.get("mcp_servers", {})
    if not isinstance(raw, dict):
        raise McpConfigError("mcp_servers 必须是服务配置表")
    return raw


@dataclass(frozen=True, slots=True)
class McpSettings:
    """让内核和菜单读取同一份 MCP 服务配置。"""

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
