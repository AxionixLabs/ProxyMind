# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest

from agent.harness.execution.resources import ExecutionResources


def _resources(
) -> tuple[ExecutionResources, SimpleNamespace]:
    runtime = SimpleNamespace(with_session=AsyncMock())
    runtime_builder = Mock(return_value=runtime)

    async def await_cleanup(awaitable):
        return await awaitable

    resources = ExecutionResources(
        tool_runtime_builder=runtime_builder,
        mcp_config=None,
        await_cleanup=await_cleanup,
    )
    return resources, SimpleNamespace(
        runtime=runtime,
        sources=runtime_builder.call_args.args[0],
    )


def test_execution_resources_own_service_profile_and_environment_snapshot() -> None:
    resources, _owned = _resources()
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
    resources, _owned = _resources()

    with pytest.raises(RuntimeError, match="not linked"):
        resources.set_service_tool_profile("api")


@pytest.mark.anyio
async def test_execution_resources_close_owned_runtime_resources() -> None:
    resources, owned = _resources()
    resources.external_mcp.reset = Mock()
    resources.link_service(tool_profile="api")

    await resources.close()

    assert not resources.is_service_linked()
    resources.external_mcp.reset.assert_called_once_with()


@pytest.mark.anyio
async def test_execution_resources_delegate_complete_tool_session_contract() -> None:
    resources, owned = _resources()
    callback = AsyncMock()
    before_user_flow = AsyncMock()
    owned.runtime.with_session.return_value = "completed"

    result = await resources.with_mcp_session(
        {"primary": {"model": "test-model"}},
        callback,
        before_user_flow=before_user_flow,
    )

    assert result == "completed"
    owned.runtime.with_session.assert_awaited_once_with(
        {"primary": {"model": "test-model"}},
        callback,
        before_user_flow=before_user_flow,
    )
