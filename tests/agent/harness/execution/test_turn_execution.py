# -*- coding: utf-8 -*-

import main as application_composition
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
from agent.application.turns.execution import TurnExecution
from agent.harness.sessions.conversation import ConversationTurn
from agent.harness.execution import root_runner as root_turns
from agent.harness.process_lifecycle import ProcessLifecycle
from agent.domain.policies import preset_permissions


@pytest.mark.anyio
@pytest.mark.parametrize("remote", [False, True])
async def test_root_turn_binding_does_not_forward_session_owned_ledger(
    monkeypatch, remote,
) -> None:
    run_root_turn = AsyncMock(return_value=RunResult(status="completed"))
    monkeypatch.setattr(
        application_composition,
        "run_root_turn",
        run_root_turn,
    )
    conversation = SimpleNamespace(transcript_factory=Mock(), history=Mock())
    controller = SimpleNamespace(
        local_sessions=Mock(remote=remote),
        terminals=Mock(),
        features=application_composition.FeatureSettings(),
        agent_settings=application_composition.AgentSettings(),
        elicitation=None,
        conversation=conversation,
        approval_coordinator=object(),
        execution=object(),
        turn_foreground_lifecycle=object(),
        frontend=SimpleNamespace(
            session_factory=Mock(),
            runtime=object(),
        ),
    )

    runner = application_composition.BoundRootTurnRunner()
    local = {"primary": {"model": "local-only"}}
    await runner(controller, local, message="inspect", permissions=preset_permissions("full-access"))

    assert run_root_turn.await_args.args == (conversation, {} if remote else local)
    assert "use_host_tools" not in run_root_turn.await_args.kwargs
    permissions = run_root_turn.await_args.kwargs["permissions"]
    assert permissions.approval_policy == ("on-request" if remote else "never")
    kernel = run_root_turn.await_args.kwargs["kernel"]
    assert kernel.runtime is controller.local_sessions.runtime
    assert kernel.terminals is controller.terminals
    assert "execution_runtime" not in run_root_turn.await_args.kwargs
    assert "protocol_client" not in run_root_turn.await_args.kwargs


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
        metadata={"origin": "test"},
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
            metadata={"sid": "sid_other"},
        )


def test_turn_execution_allows_empty_text_but_requires_string() -> None:
    prepared = _child_execution()

    empty = TurnExecution(
        context=prepared.context,
        message="",
    )

    assert empty.message == ""

    with pytest.raises(TypeError, match="message must be a string"):
        TurnExecution(
            context=prepared.context,
            message=None,
        )


def test_turn_execution_normalizes_additional_context() -> None:
    prepared = _child_execution()

    execution = TurnExecution(
        context=prepared.context,
        message=prepared.message,
        additional_context=[" first ", "", "second"],
    )

    assert execution.additional_context == ("first", "second")

    with pytest.raises(TypeError, match="entries must be strings"):
        TurnExecution(
            context=prepared.context,
            message=prepared.message,
            additional_context=["valid", 1],
        )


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

    async def stream_turn(execution, _prefs, options, _factory):
        captured.append({"turn_execution": execution, **options})
        return RunResult(status="completed", assistant_text="done")

    kernel = SimpleNamespace(run=stream_turn, review=review)

    host = SimpleNamespace(
        permissions=permissions,
        history_workspace="D:/workspace",
        workspace_root="D:/workspace",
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
        frontend=SimpleNamespace(runtime=runtime, application=Mock()),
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
