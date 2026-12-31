# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import hashlib
import json
import uuid
from dataclasses import replace
from pathlib import Path

from agent.protocol.json_value import ThawedJsonValue
from agent.ports.mcp_runtime import (
    McpConfigReader,
    McpConnectionState,
    McpControlRequest,
    McpControlResult,
    McpRuntimeSnapshot,
    McpServiceOutcome,
    McpServiceSnapshot,
    McpSingleService,
)


class McpRuntimeOwner:
    """只持有工作区内的菜单选择和上次内核快照，不创建外接连接。"""

    def __init__(self, config: McpConfigReader | None) -> None:
        """保存配置读取端口，首次显示菜单时读取服务。"""
        self._config = config
        self._selection: dict[str, bool] = {}
        self._observed: dict[str, McpServiceSnapshot | McpConnectionState] = {}
        self._revision: bytes | None = None
        self.reset()

    def reset(self) -> None:
        """切换工作区时清除临时选择，使之前的菜单请求失效。"""
        self._id = uuid.uuid4().hex
        self._connection_revision = self._id
        self._selection.clear()
        self._observed.clear()

    @property
    def observed_services(self) -> tuple[McpServiceSnapshot, ...]:
        """返回内核已发现的全部服务，包含仅用于展示的内置连接。"""
        return tuple(entry for entry in self._observed.values() if isinstance(entry, McpServiceSnapshot))

    def invalidate_service(self, name: str) -> None:
        """取消链接或切换授权范围时丢弃旧目录，忽略仍在途的状态响应。"""
        self._observed.pop(name, None)
        self._connection_revision = uuid.uuid4().hex

    @property
    def connection_revision(self) -> str:
        """拒绝旧工作区或重启前连接发来的状态。"""
        return self._connection_revision

    def selections(self, servers: ThawedJsonValue) -> dict[str, bool]:
        """服务配置变化时使旧菜单与临时授权失效，避免同名服务继承授权。"""
        revision = hashlib.sha256(json.dumps(servers, sort_keys=True).encode()).digest()
        if revision != self._revision:
            self.reset()
            self._revision = revision
        return dict(self._selection)

    def observe(self, services: dict[str, McpServiceSnapshot]) -> None:
        """接收已完成轮次的内核快照。"""
        self._observed = dict(services)

    def observe_startup(self, name: str, state: McpConnectionState) -> None:
        """只替换对应服务的状态，重启期间不展示上一个连接的工具。"""
        self._observed[name] = state

    @property
    def snapshot(self) -> McpRuntimeSnapshot:
        """将有效配置与内核最后一次报告的状态合并。"""
        workspace = str(self._config.workspace if self._config else Path.cwd())
        servers = self._config.load().get("mcp_servers", {}) if self._config else {}
        self.selections(servers)
        services = []
        for name, values in servers.items():
            enabled = values.get("enabled", True)
            current = self._observed.get(name)
            entry = McpServiceSnapshot(
                name, f"mcp__{name}__", enabled, "pending" if self._selection.get(name, enabled) else "stopped",
                "stdio" if values.get("command") else "streamable_http",
            )
            if current is not None and self._selection.get(name, enabled):
                if isinstance(current, McpServiceSnapshot):
                    entry = replace(current, config_enabled=enabled, transport=entry.transport)
                else:
                    entry = replace(entry, state=current)
            services.append(entry)
        return McpRuntimeSnapshot(self._id, workspace, tuple(services))

    async def control(self, request: McpControlRequest) -> McpControlResult:
        """只调整下一轮的服务选择，不中断在途工具。"""
        snapshot = self.snapshot
        if (request.runtime_id, request.workspace) != (snapshot.runtime_id, snapshot.workspace):
            raise RuntimeError("MCP workspace changed")
        targets = snapshot.services
        if isinstance(request.target, McpSingleService):
            key = request.target.config_key
            targets = tuple(item for item in targets if item.config_key == key)
            if not targets:
                raise RuntimeError("MCP service no longer configured")
        outcomes = []
        for entry in targets:
            name = entry.config_key
            if request.action == "status":
                outcomes.append(McpServiceOutcome(name, "unchanged", entry))
                continue
            if request.action in {"start", "restart"} and not entry.config_enabled:
                self._selection.pop(name, None)
                self._observed.pop(name, None)
                disabled = replace(entry, state="stopped", tools=(), discovered=0)
                outcomes.append(McpServiceOutcome(name, "disabled", disabled))
                continue
            enabled = request.action != "stop"
            self._selection[name] = enabled
            self._observed.pop(name, None)
            updated = replace(entry, state="pending" if enabled else "stopped", tools=(), discovered=0)
            outcomes.append(McpServiceOutcome(name, "applied", updated))
        if request.action == "restart" and any(item.outcome == "applied" for item in outcomes):
            self._connection_revision = uuid.uuid4().hex
        return McpControlResult(request, tuple(outcomes))


if __name__ == '__main__':
    pass
