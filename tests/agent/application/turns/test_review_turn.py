# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.application.turns.reviews import (
    create_review_command,
    discover_review_tools,
    review_request_hint,
    review_target_hint,
    review_wire_tools,
)
from protocol.schema.review import (
    ClientReviewWorkspace,
    ReviewBaseBranchTarget,
    ReviewCodeLocation,
    ReviewCommitTarget,
    ReviewCustomTarget,
    ReviewFinding,
    ReviewLineRange,
    ReviewOutput,
    ReviewUncommittedTarget,
)
CID = "cid_demo_12345678"
SID = "sid_demo_x_abcdef"
TURN_ID = "turn_review_01"
REVIEW_ITEM_ID = "review_item_01"


def _catalog():
    return [
        {
            "name": name,
            "description": name,
            "inputSchema": {"type": "object"},
            "meta": {
                "client_builtin": True,
                "domain": "coding",
                "class": "shell",
            },
        }
        for name in ("exec_command", "write_stdin")
    ]


def _tools():
    return review_wire_tools(_catalog())


def _command(*, target=None):
    resolved_target = target or ReviewCustomTarget(
        "Focus on lifecycle correctness."
    )
    return create_review_command(
        session_mode="existing",
        local_session_id="tui_session_01",
        cid=CID,
        sid=SID,
        turn_id=TURN_ID,
        target=resolved_target,
        workspace=ClientReviewWorkspace.create(),
        pref_config={"primary": {"model": "test-model"}},
        environment_snapshot={"platform": "test"},
        tools=_tools(),
    )


def test_create_review_command_projects_only_wire_llm_fields_and_tools() -> None:
    command = create_review_command(
        session_mode="existing",
        local_session_id="tui_session_01",
        cid=CID,
        sid=SID,
        turn_id=TURN_ID,
        target=ReviewCustomTarget("Focus on lifecycle correctness."),
        workspace=ClientReviewWorkspace.create(),
        pref_config={
            "primary": {
                "name": "OpenAI",
                "kind": "openai_compatible",
                "enabled": True,
                "route": "responses",
                "model": "gpt-test",
                "apikey": "test-key",
                "base_url": "https://example.test/v1",
                "reasoning_effort": "xhigh",
            },
            "hosted_tools": {"groups": {"sandbox_cloud": False}},
        },
        environment_snapshot=None,
        tools=_tools(),
    )

    execution = command.request.to_dict()["execution"]
    assert "test-key" not in repr(command.to_dict())
    assert execution["llm_conf"] == {
        "primary": {
            "provider": "openai_compatible",
            "route": "responses",
            "model": "gpt-test",
            "apikey": "",
            "base_url": "https://example.test/v1",
            "reasoning_effort": "xhigh",
        },
    }
    assert [tool["name"] for tool in execution["tools"]] == [
        "exec_command",
        "write_stdin",
    ]
    assert all(
        tool["annotations"] == {
            "readOnlyHint": True,
            "destructiveHint": False,
            "openWorldHint": False,
        }
        for tool in execution["tools"]
    )
    assert all("meta" not in tool for tool in execution["tools"])
    assert execution["hosted_tools"] is None


def test_review_wire_tools_reject_missing_or_non_client_capabilities() -> None:
    with pytest.raises(RuntimeError, match="exec_command"):
        review_wire_tools(_catalog()[1:])

    catalog = _catalog()
    catalog[0]["meta"]["external"] = True
    with pytest.raises(RuntimeError, match="exec_command"):
        review_wire_tools(catalog)

    catalog = _catalog()
    catalog[0]["meta"]["client_builtin"] = False
    with pytest.raises(RuntimeError, match="exec_command"):
        review_wire_tools(catalog)


@pytest.mark.anyio
async def test_discover_review_tools_uses_one_runtime_catalog() -> None:
    runtime = SimpleNamespace(with_mcp_session=AsyncMock())

    async def run_callback(pref_config, callback):
        assert pref_config == {"primary": {"model": "test"}}
        return await callback(SimpleNamespace(), _catalog())

    runtime.with_mcp_session.side_effect = run_callback
    tools = await discover_review_tools(
        runtime,
        {"primary": {"model": "test"}},
    )

    assert {tool["name"] for tool in tools} == {
        "exec_command",
        "write_stdin",
    }


@pytest.mark.parametrize(
    ("target", "hint"),
    (
        (ReviewUncommittedTarget(), "current changes"),
        (ReviewBaseBranchTarget("main"), "changes against 'main'"),
        (ReviewCommitTarget("a" * 40, "Fix race"), "commit aaaaaaa: Fix race"),
        (ReviewCustomTarget("Focus on races"), "Focus on races"),
    ),
)
def test_review_target_and_request_hints_share_typed_source(target, hint) -> None:
    assert review_target_hint(target) == hint
    assert review_request_hint(_command(target=target).request) == hint
