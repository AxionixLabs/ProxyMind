# -*- coding: utf-8 -*-

"""通过真实菜单与工作区配置验证服务的选择范围和生命周期。"""

from types import SimpleNamespace

import pytest

from agent.harness.mcp.owner import McpRuntimeOwner
from agent.ports.mcp_runtime import (
    McpAllServices,
    McpControlRequest,
    McpSingleService,
)


@pytest.mark.parametrize("key", ["", " ", None])
def test_empty_service_is_not_all(key):
    with pytest.raises(ValueError):
        McpSingleService(key)


@pytest.mark.parametrize("action", ["force stop", "stop extra", "unknown", "", "START"])
def test_unparsed_actions_are_rejected(action):
    with pytest.raises(ValueError):
        McpControlRequest("current", "/workspace", action, McpAllServices())


@pytest.mark.parametrize("runtime_id, workspace", [("", "/workspace"), ("current", " ")])
def test_selection_requires_a_frozen_workspace_and_runtime(runtime_id, workspace):
    with pytest.raises(ValueError):
        McpControlRequest(runtime_id, workspace, "force", McpAllServices())


@pytest.mark.anyio
async def test_selection_and_restart_only_apply_to_the_requested_services(tmp_path):
    servers = {
        "all": {"command": "runner", "enabled": True},
        "docs": {"command": "offline", "enabled": False},
    }
    menu = McpRuntimeOwner(SimpleNamespace(workspace=tmp_path, load=lambda: {"mcp_servers": servers}))
    snapshot = menu.snapshot
    revision = menu.connection_revision

    async def select(action, target):
        request = McpControlRequest(snapshot.runtime_id, snapshot.workspace, action, target)
        result = await menu.control(request)
        return {item.config_key: item.outcome for item in result.services}

    with pytest.raises(TypeError):
        await select("force", None)
    with pytest.raises(RuntimeError, match="no longer configured"):
        await select("stop", McpSingleService("missing"))
    assert await select("status", McpAllServices()) == {"all": "unchanged", "docs": "unchanged"}
    assert not menu.selections(servers)
    assert await select("force", McpAllServices()) == {"all": "applied", "docs": "applied"}
    assert await select("stop", McpSingleService("all")) == {"all": "applied"}
    assert menu.selections(servers) == {"all": False, "docs": True}
    assert await select("restart", McpSingleService("docs")) == {"docs": "disabled"}
    assert menu.connection_revision == revision
    assert menu.selections(servers) == {"all": False}
    assert await select("start", McpAllServices()) == {"all": "applied", "docs": "disabled"}
    assert menu.connection_revision == revision
    for _ in range(2):
        previous = menu.connection_revision
        assert await select("restart", McpAllServices()) == {"all": "applied", "docs": "disabled"}
        assert previous != menu.connection_revision
    assert servers["docs"]["enabled"] is False
