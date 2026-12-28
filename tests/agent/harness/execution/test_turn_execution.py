# -*- coding: utf-8 -*-

import asyncio
import main as application_composition
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock
)

import pytest

from agent.application.turns.run_result import RunResult
from agent.application.turns.foreground import (
    ApplicationTurnForegroundLifecycle,
)
from agent.application.turns.context import (
    AgentContext,
    TurnContext
)
from agent.harness.hooks.runtime import HookRuntime
from agent.application.hooks.context import HookExecutionContext
from agent.application.turns.execution import TurnExecution
from agent.harness.hooks.scope import HookExecutionScope
from agent.harness.hooks.scope import resolve_hook_scope
from agent.stores.approvals.ledger import ApprovalCallLedger
from agent.harness.sessions.conversation import ConversationTurn
from agent.harness.execution import root_runner as root_turns
from agent.application.turns.transcript import build_turn_input_payload
from agent.harness.execution.turn_runner import execute_turn
from agent.harness.process_lifecycle import ProcessLifecycle
from infrastructure.persistence.transcripts import (
    ConversationTranscriptStore,
    TranscriptReader,
)
from agent.domain.policies import preset_permissions


class _ExecutionController(object):
    def __init__(self) -> None:
        self.sessions = []

    async def with_mcp_session(self, pref_config, function):
        self.sessions.append(pref_config)
        return await function(
            "session",
            [{"name": "tool", "meta": {"domain": "coding"}}],
        )

    @staticmethod
    async def await_cleanup(awaitable) -> None:
        await awaitable

    def tool_profile_for_turn(self):
        return None


@pytest.mark.anyio
async def test_root_turn_binding_does_not_forward_session_owned_ledger(
    monkeypatch,
) -> None:
    run_root_turn = AsyncMock(return_value=RunResult(status="completed"))
    monkeypatch.setattr(
        application_composition,
        "run_root_turn",
        run_root_turn,
    )
    conversation = SimpleNamespace(transcript_factory=Mock(), history=Mock())
    controller = SimpleNamespace(
        local_sessions=Mock(),
        features=application_composition.FeatureSettings(),
        agent_settings=application_composition.AgentSettings(),
        runtime_services=SimpleNamespace(tool_execution=Mock(), create_effect_journal=Mock()),
        elicitation=None,
        conversation=conversation,
        approval_coordinator=object(),
        workspace_runtime=SimpleNamespace(
            execution_policy=object(),
            coding=SimpleNamespace(preview_patch=Mock()),
        ),
        execution=object(),
        turn_foreground_lifecycle=object(),
        frontend=SimpleNamespace(
            session_factory=Mock(),
            runtime=object(),
        ),
    )

    runner = application_composition.BoundRootTurnRunner()
    await runner(controller, {}, message="inspect")

    assert run_root_turn.await_args.args == (conversation, {})
    kernel = run_root_turn.await_args.kwargs["kernel"]
    assert kernel.runtime is controller.local_sessions.runtime
    assert kernel.tool_execution is controller.runtime_services.tool_execution
    assert kernel.effect_journal is controller.runtime_services.create_effect_journal
    controller.runtime_services.create_effect_journal.assert_not_called()
    assert "protocol_client" not in run_root_turn.await_args.kwargs
    assert "approval_ledger" not in run_root_turn.await_args.kwargs


def _empty_hook_scope(context: TurnContext) -> HookExecutionScope:
    return HookExecutionScope(
        context=HookExecutionContext.from_turn(context),
        dispatcher=HookRuntime.empty(),
    )


def _child_execution() -> TurnExecution:
    agent = AgentContext.root("sid_root").child(
        "explore",
        "inspect",
        agent_id="agent_child",
    )
    context = TurnContext.create(
        agent=agent,
        cid="cid_child",
        sid="sid_child",
        source="subagent",
        pref_config={"primary": {"model": "test-model"}},
        cwd=".",
        permissions=preset_permissions("auto"),
        turn_id="turn_child",
    )
    return TurnExecution(
        context=context,
        message="inspect workspace",
        hook_scope=_empty_hook_scope(context),
        metadata={"origin": "test"},
    )


def _root_execution() -> TurnExecution:
    child = _child_execution()
    context = TurnContext.create(
        agent=AgentContext.root(child.context.sid),
        cid=child.context.cid,
        sid=child.context.sid,
        source="tui",
        pref_config={},
        cwd=child.context.cwd,
        permissions=child.context.permissions,
        turn_id=child.context.turn_id,
    )
    return TurnExecution(
        context=context,
        message=child.message,
        hook_scope=_empty_hook_scope(context),
        metadata=child.metadata,
    )


def test_turn_execution_fixes_context_session_metadata() -> None:
    execution = _child_execution()

    assert execution.metadata == {
        "origin": "test",
        "cid": "cid_child",
        "sid": "sid_child",
    }

    with pytest.raises(ValueError, match="metadata sid"):
        TurnExecution(
            context=execution.context,
            message=execution.message,
            hook_scope=execution.hook_scope,
            metadata={"sid": "sid_other"},
        )


def test_turn_execution_allows_empty_text_but_requires_string() -> None:
    prepared = _child_execution()

    empty = TurnExecution(
        context=prepared.context,
        message="",
        hook_scope=prepared.hook_scope,
    )

    assert empty.message == ""

    with pytest.raises(TypeError, match="message must be a string"):
        TurnExecution(
            context=prepared.context,
            message=None,
            hook_scope=prepared.hook_scope,
        )


def test_turn_execution_normalizes_additional_context() -> None:
    prepared = _child_execution()

    execution = TurnExecution(
        context=prepared.context,
        message=prepared.message,
        hook_scope=prepared.hook_scope,
        additional_context=[" first ", "", "second"],
    )

    assert execution.additional_context == ("first", "second")

    with pytest.raises(TypeError, match="entries must be strings"):
        TurnExecution(
            context=prepared.context,
            message=prepared.message,
            hook_scope=prepared.hook_scope,
            additional_context=["valid", 1],
        )


def test_turn_execution_rejects_hook_scope_from_another_turn() -> None:
    prepared = _child_execution()
    other_context = TurnContext.create(
        agent=prepared.context.agent,
        cid=prepared.context.cid,
        sid=prepared.context.sid,
        source=prepared.context.source,
        pref_config={},
        cwd=prepared.context.cwd,
        permissions=prepared.context.permissions,
        turn_id="turn_other",
    )

    with pytest.raises(ValueError, match="does not belong to hook scope"):
        TurnExecution(
            context=prepared.context,
            message=prepared.message,
            hook_scope=_empty_hook_scope(other_context),
        )


@pytest.mark.anyio
async def test_execute_turn_does_not_require_root_conversation_or_frontend() -> None:
    host = _ExecutionController()
    execution = _root_execution()
    received = []

    async def operation(prepared, session, tools):
        received.append((prepared, session, tools))
        return RunResult(status="completed", assistant_text="done")

    result = await execute_turn(
        host,
        {"primary": {"model": "test-model"}},
        execution,
        operation,
    )

    assert result.status == "completed"
    assert host.sessions == [{"primary": {"model": "test-model"}}]
    assert received == [(
        execution,
        "session",
        [{"name": "tool", "meta": {"domain": "coding"}}],
    )]
    assert not hasattr(host, "conversation")
    assert not hasattr(host, "frontend")


@pytest.mark.anyio
async def test_execute_turn_applies_explicit_tool_filter_policy() -> None:
    host = _ExecutionController()
    received = []

    async def with_mcp_session(_pref_config, function):
        return await function("session", [
            {
                "name": "shell_command",
                "meta": {"client_builtin": True, "domain": "coding"},
            },
            {"name": "device_info", "meta": {"domain": "device"}},
            {
                "name": "nexus_http_request",
                "meta": {"domain": "bench", "class": "nexus"},
            },
            {
                "name": "plan_steps",
                "meta": {
                    "client_builtin": True,
                    "domain": "client",
                    "class": "loop",
                },
            },
            {
                "name": "spawn_agent",
                "meta": {
                    "client_builtin": True,
                    "domain": "client",
                    "class": "agent",
                },
            },
            {"name": "external_tool", "meta": {"external": True}},
        ])

    async def operation(_prepared, _session, tools):
        received.extend(tools)
        return RunResult(status="completed")

    host.with_mcp_session = with_mcp_session

    await execute_turn(
        host,
        {},
        _root_execution(),
        operation,
        tool_filter_mode="api",
    )

    assert received == [
        {
            "name": "shell_command",
            "meta": {"client_builtin": True, "domain": "coding"},
        },
        {
            "name": "nexus_http_request",
            "meta": {"domain": "bench", "class": "nexus"},
        },
        {
            "name": "spawn_agent",
            "meta": {
                "client_builtin": True,
                "domain": "client",
                "class": "agent",
            },
        },
        {"name": "external_tool", "meta": {"external": True}},
    ]


@pytest.mark.anyio
async def test_execute_turn_preserves_explicit_unfiltered_snapshot() -> None:
    host = _ExecutionController()
    host.tool_profile_for_turn = Mock(return_value="api")
    received = []
    tools = [
        {"name": "device_info", "meta": {"domain": "device"}},
        {
            "name": "nexus_http_request",
            "meta": {"domain": "bench", "class": "nexus"},
        },
    ]

    async def with_mcp_session(_pref_config, function):
        return await function("session", tools)

    async def operation(_prepared, _session, visible):
        received.extend(visible)
        return RunResult(status="completed")

    host.with_mcp_session = with_mcp_session

    await execute_turn(
        host,
        {},
        _root_execution(),
        operation,
        tool_filter_mode=None,
    )

    assert received == tools
    host.tool_profile_for_turn.assert_not_called()


@pytest.mark.anyio
async def test_execute_turn_uses_linked_tool_service_profile() -> None:
    host = _ExecutionController()
    host.tool_profile_for_turn = Mock(return_value="app")
    received = []

    async def with_mcp_session(_pref_config, function):
        return await function("session", [
            {"name": "device_info", "meta": {"domain": "device"}},
            {
                "name": "nexus_http_request",
                "meta": {"domain": "bench", "class": "nexus"},
            },
            {
                "name": "plan_steps",
                "meta": {
                    "client_builtin": True,
                    "domain": "client",
                    "class": "loop",
                },
            },
        ])

    async def operation(_prepared, _session, tools):
        received.extend(tools)
        return RunResult(status="completed")

    host.with_mcp_session = with_mcp_session

    await execute_turn(
        host,
        {},
        _root_execution(),
        operation,
    )

    assert [tool["name"] for tool in received] == [
        "device_info",
        "plan_steps",
    ]
    host.tool_profile_for_turn.assert_called_once_with()


@pytest.mark.anyio
async def test_concurrent_turn_executions_keep_contexts_isolated() -> None:
    host = _ExecutionController()
    first = _child_execution()
    second_context = TurnContext.create(
        agent=AgentContext.root("sid_root").child(
            "review",
            "review",
            agent_id="agent_review",
        ),
        cid="cid_review",
        sid="sid_review",
        source="subagent",
        pref_config={},
        cwd=".",
        permissions=preset_permissions("auto"),
        turn_id="turn_review",
    )
    second = TurnExecution(
        context=second_context,
        message="review workspace",
        hook_scope=_empty_hook_scope(second_context),
        metadata={"origin": "review"},
    )
    started = []
    release = asyncio.Event()
    captured = []

    async def operation(prepared, _session, _tools):
        started.append(prepared.context.turn_id)
        if len(started) == 2:
            release.set()
        await release.wait()
        captured.append((
            prepared.context.agent.agent_id,
            dict(prepared.metadata),
        ))
        return RunResult(status="completed")

    results = await asyncio.gather(
        execute_turn(host, {}, first, operation),
        execute_turn(host, {}, second, operation),
    )

    assert [result.status for result in results] == ["completed", "completed"]
    assert set(agent_id for agent_id, _metadata in captured) == {
        "agent_child",
        "agent_review",
    }
    assert {metadata["sid"] for _agent_id, metadata in captured} == {
        "sid_child",
        "sid_review",
    }


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("failure", "terminal_event", "terminal_status"),
    [
        (RuntimeError("session failed"), "turn.failed", "failed"),
        (asyncio.CancelledError(), "turn.interrupted", "interrupted"),
    ],
)
async def test_execute_turn_records_input_when_session_setup_stops(
    tmp_path,
    failure,
    terminal_event,
    terminal_status,
) -> None:
    path = tmp_path / "session.jsonl"
    prepared = _root_execution()
    context = replace(
        prepared.context,
        transcript_path=str(path),
        transcript_factory=ConversationTranscriptStore.writer,
        session_started=True,
        session_start_reason="initial",
    )
    execution = TurnExecution(
        context=context,
        message="inspect workspace",
        hook_scope=_empty_hook_scope(context),
        input_payload=build_turn_input_payload(
            "inspect workspace",
            attachments=[{"filename": "screen.png", "kind": "image"}],
            extras={"selection": {"x": 10, "y": 20}},
        ),
    )
    operation_calls = []

    class Controller(_ExecutionController):
        transcripts = ConversationTranscriptStore

        async def with_mcp_session(self, _pref_config, _function):
            raise failure

    async def operation(*args):
        operation_calls.append(args)
        return RunResult(status="completed")

    with pytest.raises(type(failure)):
        await execute_turn(
            Controller(),
            {},
            execution,
            operation,
        )

    entries = TranscriptReader(path).read()

    assert not operation_calls
    assert [entry.event for entry in entries] == [
        "session.started",
        "turn.started",
        "message.created",
        terminal_event,
    ]
    assert entries[2].payload == {
        "content": "inspect workspace",
        "attachments": [{"filename": "screen.png", "kind": "image"}],
        "extras": {"selection": {"x": 10, "y": 20}},
    }
    assert entries[3].payload["status"] == terminal_status


@pytest.mark.anyio
@pytest.mark.parametrize("review", [False, True])
async def test_root_calling_composes_conversation_and_terminal_lifecycle(
    monkeypatch, review,
) -> None:
    permissions = preset_permissions("auto")
    runtime = SimpleNamespace(
        begin_terminal_progress=Mock(),
        end_terminal_progress=Mock(),
    )
    captured = []
    resolved_scopes = []

    async def stream_turn(execution, _prefs, _session, _tools, options, _factory):
        assert _session == (None if review else "session")
        assert _tools == []
        captured.append({"turn_execution": execution, **options})
        return RunResult(status="completed", assistant_text="done")

    kernel = SimpleNamespace(run=stream_turn, review=review)

    async def with_mcp_session(_pref_config, function):
        assert not review, "read-only reviews must not connect to MCP servers"
        return await function("session", [])

    def hook_scope(context):
        if isinstance(context, TurnContext):
            context = HookExecutionContext.from_turn(context)
        scope = HookExecutionScope(
            context=context,
            dispatcher=HookRuntime.empty(),
        )
        resolved_scopes.append(scope)
        return scope

    host = SimpleNamespace(
        permissions=permissions,
        history_workspace="D:/workspace",
        workspace_root="D:/workspace",
        permission_grants=None,
        output_record_path="D:/logs/output.log",
        transcript_path_for_session=(
            lambda _sid: "D:/sessions/session.jsonl"
        ),
        report=SimpleNamespace(output_record_path="D:/logs/output.log"),
        transcripts=SimpleNamespace(
            path_for_session=lambda _sid: "D:/sessions/session.jsonl",
        ),
        begin_turn=AsyncMock(return_value=ConversationTurn(
            cid="cid_root",
            sid="sid_root",
            turn_index=1,
            session_started=True,
            start_reason="calling",
            additional_context=("queued context",),
            system_message="queued system",
        )),
        with_mcp_session=with_mcp_session,
        frontend=SimpleNamespace(runtime=runtime, application=Mock()),
        hook_scope_provider=SimpleNamespace(
            hook_scope=Mock(side_effect=hook_scope),
        ),
        approval_call_ledger=ApprovalCallLedger(),
        approval_ledger=ApprovalCallLedger(),
        tool_profile_for_turn=Mock(return_value=None),
    )

    activity = SimpleNamespace(
        active=True,
        enabled=False,
        start_wait=AsyncMock(),
        stop=AsyncMock(),
    )
    result = await root_turns.run_root_turn(
        host,
        {"primary": {"model": "test-model"}},
        message="hello",
        metadata={"origin": "test"},
        kernel=kernel,
        execution_runtime=host,
        lifecycle=ApplicationTurnForegroundLifecycle(
            host.frontend,
            activity,
            ProcessLifecycle(),
            Mock(),
        ),
    )

    assert result.status == "completed"
    host.begin_turn.assert_called_once_with(
        cid=None,
        sid=None,
        title="hello",
        source="calling",
        session_mode=None,
    )
    streamed_execution = captured[0]["turn_execution"]
    context = streamed_execution.context
    assert context.agent.agent_id == "root"
    assert context.sid == "sid_root"
    assert context.output_record_path == "D:/logs/output.log"
    assert context.transcript_path == "D:/sessions/session.jsonl"
    assert streamed_execution.hook_scope is resolved_scopes[0]
    host.hook_scope_provider.hook_scope.assert_called_once_with(
        HookExecutionContext.from_turn(context)
    )
    assert dict(streamed_execution.metadata) == {
        "origin": "test",
        "cid": "cid_root",
        "sid": "sid_root",
    }
    assert streamed_execution.additional_context == ("queued context",)
    assert streamed_execution.system_message == "queued system"
    assert "message" not in captured[0]
    assert "metadata" not in captured[0]
    assert "permissions" not in captured[0]
    assert "turn_context" not in captured[0]
    assert "hook_scope" not in captured[0]
    assert "ev_report" not in captured[0]
    runtime.begin_terminal_progress.assert_called_once_with()
    runtime.end_terminal_progress.assert_called_once_with()
    activity.start_wait.assert_awaited_once_with()
    activity.stop.assert_awaited_once_with("wait")


def test_turn_hook_scope_resolution_failure_is_explicit() -> None:
    context = _child_execution().context
    controller = SimpleNamespace(
        hook_scope=Mock(side_effect=ValueError("invalid hooks")),
    )

    with pytest.raises(ValueError, match="invalid hooks"):
        resolve_hook_scope(controller, context)

    controller.hook_scope.assert_called_once_with(
        HookExecutionContext.from_turn(context)
    )
