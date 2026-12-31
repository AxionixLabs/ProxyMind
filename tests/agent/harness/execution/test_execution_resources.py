# -*- coding: utf-8 -*-

from unittest.mock import Mock

import pytest

from agent.harness.execution.resources import ExecutionResources


def test_execution_resources_own_service_profile_and_environment_snapshot() -> None:
    resources = ExecutionResources()
    environment = {"paths": ["sample-runtime"]}

    resources.link_service(environment)
    environment["paths"].append("mutated")

    assert resources.is_service_linked()
    assert resources.tool_profile_for_turn() == "app"
    assert resources.service_exec_env_snapshot() == {"paths": ["sample-runtime"]}

    resources.set_service_tool_profile("api")
    assert resources.tool_profile_for_turn() == "api"

    resources.unlink_service()
    assert not resources.is_service_linked()
    assert resources.tool_profile_for_turn() is None
    assert resources.service_exec_env_snapshot() is None


def test_execution_resources_reject_profile_change_when_service_is_unlinked() -> None:
    resources = ExecutionResources()

    with pytest.raises(RuntimeError, match="not linked"):
        resources.set_service_tool_profile("api")


@pytest.mark.anyio
async def test_execution_resources_close_owned_runtime_resources() -> None:
    resources = ExecutionResources()
    resources.external_mcp.reset = Mock()
    resources.link_service(tool_profile="api")

    await resources.close()

    assert not resources.is_service_linked()
    resources.external_mcp.reset.assert_called_once_with()


def test_scoped_credentials_rotate_before_expiration_and_on_relink(monkeypatch):
    issue = Mock(side_effect=["one", "two", "three", "four"])
    clock = Mock(return_value=0)
    monkeypatch.setattr("agent.harness.execution.resources.time.time", clock)
    resources = ExecutionResources(issue_token=issue)
    assert resources.service_token() is None
    issue.assert_not_called()
    resources.link_service(tool_profile="app")
    assert resources.service_token() == "one"
    clock.return_value = 1799
    assert resources.service_token() == "one"
    clock.return_value = 1800
    assert resources.service_token() == "two"
    resources.set_service_tool_profile("api")
    assert resources.service_token() == "three"
    issue.assert_called_with("api")
    resources.unlink_service()
    assert resources.service_token() is None
    resources.link_service(tool_profile="api")
    assert resources.service_token() == "four"
