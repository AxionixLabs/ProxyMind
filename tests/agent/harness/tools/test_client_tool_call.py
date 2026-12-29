# -*- coding: utf-8 -*-

import asyncio
import typing
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp import types as mcp_types
from agent.ports import (
    EffectJournalDecision,
    LocalEffectReconciliationRequired,
)
from agent.composition import open_effect_journal

from agent.application.turns.context import (
    AgentContext,
    ToolInvocation,
    TurnContext,
)
from agent.harness.tools import client_calls as client_call
from agent.harness.tools.client_calls import (
    ClientToolCallOutcome,
    ClientToolCallRunner,
)
from infrastructure.mcp.tool_execution import (
    McpToolExecutionAdapter,
)
from agent.domain.policies import preset_permissions
from protocol.schema.stream_events import ExecutionEffect


def _invocation() -> ToolInvocation:
    turn = TurnContext.create(
        agent=AgentContext.root("sid-test"),
        cid="cid-test",
        sid="sid-test",
        source="test",
        pref_config={},
        cwd=".",
        permissions=preset_permissions("auto"),
    )
    return ToolInvocation(
        turn=turn,
        call_id="call-1",
        name="test_tool",
        arguments={"value": 1},
    )


def _compact_fields(
    *,
    ok: bool = True,
    text: str = "done",
    data: dict[str, typing.Any] | None = None,
) -> dict[str, typing.Any]:
    """构造客户端工具生命周期的规范化字段。"""
    return {
        "ok": ok,
        "text": text,
        "attachments": [],
        "data": {} if data is None else data,
    }


def _runner(
    *,
    tools: list[dict] | None = None,
    effect_journal=None,
) -> tuple[ClientToolCallRunner, SimpleNamespace]:
    presentation = SimpleNamespace(emit=AsyncMock())
    if effect_journal is None:
        effect_journal = SimpleNamespace(
            inspect=AsyncMock(),
            begin=AsyncMock(),
            commit=AsyncMock(),
            mark_unknown=AsyncMock(),
        )
    runner = ClientToolCallRunner(
        session=SimpleNamespace(),
        presentation=presentation,
        tools=tools if tools is not None else [{"name": "test_tool"}],
        pref_config={},
        tool_execution=McpToolExecutionAdapter(),
        activity=SimpleNamespace(
            tool_started=AsyncMock(),
            tool_completed=AsyncMock(),
            terminal_wait_started=AsyncMock(),
            terminal_wait_completed=AsyncMock(),
        ),
        effect_journal=effect_journal,
    )
    return runner, SimpleNamespace(
        presentation=presentation,
    )


def _durable_invocation(workspace: Path) -> ToolInvocation:
    base = _invocation()
    turn = TurnContext.create(
        agent=base.turn.agent,
        cid=base.turn.cid,
        sid=base.turn.sid,
        source=base.turn.source,
        pref_config={},
        cwd=str(workspace.resolve()),
        permissions=base.turn.permissions,
    )
    return ToolInvocation(
        turn=turn,
        call_id=base.call_id,
        name=base.name,
        arguments=base.arguments,
        effect=ExecutionEffect(
            effect_id="effect_client_call",
            fingerprint="a" * 64,
            replay="manual",
        ),
    )


@pytest.mark.anyio
async def test_client_tool_call_executes_invocation_arguments() -> None:

    runner, ports = _runner()
    tool_run = SimpleNamespace(
        ok=True,
        fields=_compact_fields(),
        text="done",
        cost_ms=7,
    )
    run_tool_step = AsyncMock(return_value=tool_run)
    runner.tool_execution.execute = run_tool_step

    outcome = await runner.execute(
        _invocation(),
    )
    result = outcome.result

    assert result.ok is True
    assert result.arguments == {"value": 1}
    assert result.fields == {
        "ok": True,
        "tool": "test_tool",
        "source": "client",
        "args": {"value": 1},
        "text": "done",
        "attachments": [],
        "data": {},
    }
    assert result.cost_ms == 7
    ports.presentation.emit.assert_not_awaited()
    assert run_tool_step.await_args.kwargs["invocation"].arguments == {"value": 1}


@pytest.mark.anyio
async def test_client_tool_call_projects_mcp_result_metadata() -> None:

    runner, _ports = _runner(
        tools=[{"name": "grep_packages"}],
    )
    runner.session.call_tool = AsyncMock(return_value=mcp_types.CallToolResult(
        content=[mcp_types.TextContent(type="text", text="com.example.flash")],
        structuredContent={
            "ok": True,
            "tool": "grep_packages",
            "args": {"keyword": "example", "scope": "all"},
            "text": "tool=grep_packages target=67080DLKY000BC ok=True com.example.flash",
            "attachments": [],
            "data": {
                "count": 1,
                "packages": ["com.example.flash"],
            },
            "target": "67080DLKY000BC",
        },
    ))

    invocation = replace(
        _invocation(),
        name="grep_packages",
        arguments={"keyword": "example", "scope": "all"},
    )
    outcome = await runner.execute(invocation)

    assert outcome.result.fields == {
        "ok": True,
        "tool": "grep_packages",
        "source": "client",
        "args": {"keyword": "example", "scope": "all"},
        "text": "com.example.flash",
        "attachments": [],
        "data": {
            "count": 1,
            "packages": ["com.example.flash"],
        },
    }
    assert outcome.result.ok is True
    assert outcome.result.nested_output is not None
    assert (
        outcome.result.nested_output["output"]["structuredContent"]["target"]
        == "67080DLKY000BC"
    )


@pytest.mark.anyio
async def test_empty_terminal_poll_waits_from_start_and_releases_on_cancel() -> None:
    runner, _ports = _runner()
    started = asyncio.Event()
    async def execute(*_args, **_kwargs):
        started.set()
        await asyncio.Event().wait()
    runner.tool_execution.execute = execute
    invocation = replace(
        _invocation(), name="write_stdin", arguments={"session_id": "exec-original"},
    )
    task = asyncio.create_task(runner._execute_allowed_call(
        invocation,
    ))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        runner.activity.terminal_wait_started.assert_awaited_once_with("call-1", "exec-original")
        runner.activity.terminal_wait_completed.assert_not_awaited()
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    runner.activity.terminal_wait_completed.assert_awaited_once_with("call-1", "exec-original")


@pytest.mark.anyio
async def test_durable_tool_uses_journal_before_execution(
    tmp_path: Path,
) -> None:
    order = []

    class Journal:
        async def inspect(self, effect):
            assert effect.effect_id == "effect_client_call"
            order.append("journal_inspect")
            return EffectJournalDecision("execute")

        async def begin(self, effect):
            assert effect.effect_id == "effect_client_call"
            order.append("journal_begin")
            return EffectJournalDecision("execute")

        async def commit(self, effect, result_payload):
            _ = effect, result_payload
            order.append("journal_commit")

        async def mark_unknown(self, effect, error):
            _ = effect, error
            order.append("journal_unknown")


    runner, _ = _runner(
        effect_journal=Journal(),
    )

    async def execute_tool(*args, **kwargs):
        _ = args, kwargs
        order.append("tool")
        return SimpleNamespace(
            ok=True,
            fields=_compact_fields(),
            text="done",
            cost_ms=1,
        )

    runner.tool_execution.execute = execute_tool

    outcome = await runner.execute(
        _durable_invocation(tmp_path),
    )

    assert outcome.result.ok is True
    assert order == [
        "journal_inspect",
        "journal_begin",
        "tool",
        "journal_commit",
    ]


@pytest.mark.anyio
async def test_committed_local_effect_reuses_outcome_without_hooks_or_display(
    tmp_path: Path,
) -> None:

    journal = open_effect_journal(tmp_path / "effects.db", cid="cid-test", sid="sid-test")
    runner, ports = _runner(
        effect_journal=journal,
    )
    tool_run = SimpleNamespace(
        ok=True,
        fields=_compact_fields(),
        text="done",
        cost_ms=1,
    )
    run_tool = AsyncMock(return_value=tool_run)
    runner.tool_execution.execute = run_tool
    invocation = _durable_invocation(tmp_path)

    first = await runner.execute(invocation)
    second = await runner.execute(invocation)

    assert second.result.name == first.result.name
    assert second.result.arguments == first.result.arguments
    assert second.result.ok == first.result.ok
    assert second.result.text == first.result.text
    assert second.result.fields == first.result.fields
    assert second.additional_context == first.additional_context
    assert run_tool.await_count == 1
    ports.presentation.emit.assert_not_awaited()


@pytest.mark.anyio
async def test_local_effect_commit_failure_preserves_candidate_without_retry(
    tmp_path: Path,
) -> None:
    journal = SimpleNamespace(
        inspect=AsyncMock(return_value=EffectJournalDecision("execute")),
        begin=AsyncMock(return_value=EffectJournalDecision("execute")),
        commit=AsyncMock(side_effect=OSError("disk unavailable")),
        mark_unknown=AsyncMock(),
    )

    runner, _ = _runner(
        effect_journal=journal,
    )
    runner.tool_execution.execute = AsyncMock(return_value=SimpleNamespace(
        ok=True,
        fields=_compact_fields(),
        text="done",
        cost_ms=1,
    ))

    with pytest.raises(LocalEffectReconciliationRequired) as captured:
        await runner.execute(_durable_invocation(tmp_path))
    assert captured.value.effect_id == "effect_client_call"
    assert isinstance(captured.value.__cause__, OSError)
    journal.commit.assert_awaited_once()
    runner.tool_execution.execute.assert_awaited_once()

    journal.mark_unknown.assert_awaited_once()
    persisted = journal.mark_unknown.await_args.kwargs["result_payload"]
    assert persisted == {
        "name": "test_tool",
        "arguments": {"value": 1},
        "ok": True,
        "text": "done",
        "cost_ms": 1,
        "call_id": "call-1",
        "fields": {
            "ok": True,
            "tool": "test_tool",
            "source": "client",
            "args": {"value": 1},
            "text": "done",
            "attachments": [],
            "data": {},
        },
        "additional_context": [],
    }


@pytest.mark.anyio
async def test_client_tool_call_rejects_tool_outside_turn_catalog() -> None:

    runner, _ports = _runner()
    base = _invocation()
    invocation = ToolInvocation(
        turn=base.turn,
        call_id="call-hidden",
        name="hidden_tool",
        arguments={},
    )
    runner.session.call_tool = AsyncMock()

    outcome = await runner.execute(invocation)

    assert outcome.result.ok is False
    assert "tool is unavailable in this turn: hidden_tool" in outcome.result.text
    runner.session.call_tool.assert_not_awaited()


@pytest.mark.anyio
async def test_client_tool_call_converts_execution_error() -> None:

    runner, _ports = _runner()
    runner.tool_execution.execute = AsyncMock(
        side_effect=RuntimeError("failed")
    )

    outcome = await runner.execute(
        _invocation(),
    )
    result = outcome.result

    assert result.ok is False
    assert result.text == "RuntimeError: failed"
    assert result.fields["data"] == {"error": "RuntimeError: failed"}


def test_client_tool_outcome_rejects_invalid_result() -> None:
    invalid_result: typing.Any = SimpleNamespace()
    with pytest.raises(
        TypeError,
        match="must return ClientToolCallResult",
    ):
        ClientToolCallOutcome(
            result=invalid_result
        )


def test_client_tool_result_has_no_hook_feedback_fields() -> None:
    result = client_call.ClientToolCallResult(
        name="test_tool",
        arguments={},
        ok=True,
        text="done",
        fields={
            "ok": True,
            "tool": "test_tool",
            "source": "client",
            "args": {},
            "text": "done",
            "attachments": [],
            "data": {},
        },
    )

    assert "additional_context" not in client_call.ClientToolCallResult.__slots__
