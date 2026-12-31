# -*- coding: utf-8 -*-

import asyncio

import pytest

from agent.application.approvals.core import (
    ApprovalCore,
    RunApprovalRegistry,
)
from agent.domain.approvals import (
    ActionFingerprint,
    ApprovalAction,
    ApprovalDecision,
    ApprovalDecisionKind,
    ApprovalDecisionSource,
    ApprovalFact,
    ApprovalIdentity,
    CommandApprovalAction,
    ExecutionIdentity,
    McpApprovalAction,
    McpToolAnnotations,
    McpToolDescriptor,
    ApprovalResolutionReason,
)
from agent.stores.approvals.facts import (
    InMemoryApprovalFactStore,
    SQLiteApprovalFactStore,
)


def _action(suffix: str = "one") -> CommandApprovalAction:
    return CommandApprovalAction(
        identity=ApprovalIdentity(
            session_id="session-1",
            run_id=f"run-{suffix}",
            approval_id=f"approval-{suffix}",
            action_id=f"action-{suffix}",
        ),
        execution=ExecutionIdentity(
            environment_id="workspace-write",
            execution_id=f"execution-{suffix}",
            tool_call_id=f"call-{suffix}",
        ),
        fingerprint=ActionFingerprint("a" * 64),
        command=("echo", suffix),
        cwd="D:/workspace",
    )


class _Presentation:
    def __init__(self, decision: ApprovalDecisionKind) -> None:
        self.decision = decision
        self.calls = 0

    async def present(
        self, action: ApprovalAction,
    ) -> tuple[ApprovalDecision, ApprovalDecisionSource, ApprovalResolutionReason]:
        self.calls += 1
        return (
            ApprovalDecision(kind=self.decision, action_fingerprint=action.fingerprint),
            ApprovalDecisionSource.USER,
            ApprovalResolutionReason.USER,
        )


@pytest.mark.anyio
async def test_registry_deduplicates_same_identity_and_rejects_conflict() -> None:
    action = _action()
    registry = RunApprovalRegistry()
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def operation():
        calls.append("request")
        started.set()
        await release.wait()
        from agent.domain.approvals import ApprovalFact

        return ApprovalFact.requested(action)

    first = asyncio.create_task(registry.run(action, operation))
    await started.wait()
    second = asyncio.create_task(registry.run(action, operation))
    conflict = CommandApprovalAction(
        identity=action.identity,
        execution=action.execution,
        fingerprint=ActionFingerprint("b" * 64),
        command=action.command,
        cwd=action.cwd,
    )
    with pytest.raises(ValueError, match="identity"):
        await registry.run(conflict, operation)

    release.set()
    assert (await first) == (await second)
    assert calls == ["request"]


@pytest.mark.anyio
async def test_shared_approval_only_cancels_when_last_waiter_leaves() -> None:
    registry = RunApprovalRegistry()
    entered, release, ended = asyncio.Event(), asyncio.Event(), asyncio.Event()
    action = _action("cancellation")

    async def pending() -> ApprovalFact:
        entered.set()
        try:
            await release.wait()
            return ApprovalFact.requested(action)
        finally:
            ended.set()

    first = asyncio.create_task(registry.run(action, pending))
    await entered.wait()
    second = asyncio.create_task(registry.run(action, pending))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert not ended.is_set() and not second.done()
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    assert ended.is_set()
    release.set()
    assert await registry.run(action, pending) == ApprovalFact.requested(action)


@pytest.mark.anyio
async def test_registry_shares_identical_mcp_actions_with_distinct_call_ids() -> None:
    registry = RunApprovalRegistry()
    descriptor = McpToolDescriptor(
        server="docs",
        exposed_name="mcp__docs__lookup",
        tool_name="lookup",
        schema_fingerprint=ActionFingerprint("schema"),
        annotations=McpToolAnnotations(read_only_hint=False),
    )

    def action(call_id: str) -> McpApprovalAction:
        return McpApprovalAction(
            identity=ApprovalIdentity(
                session_id="session-1",
                run_id="run-mcp",
                approval_id=f"approval-{call_id}",
                action_id=call_id,
            ),
            execution=ExecutionIdentity(
                environment_id="workspace-write",
                execution_id="run-mcp",
                tool_call_id=call_id,
            ),
            fingerprint=ActionFingerprint("mcp-action"),
            descriptor=descriptor,
            arguments_fingerprint=ActionFingerprint("arguments"),
        )

    first_action = action("call-1")
    second_action = action("call-2")
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    async def operation():
        calls.append("request")
        started.set()
        await release.wait()
        from agent.domain.approvals import ApprovalFact

        return ApprovalFact.requested(first_action)

    first = asyncio.create_task(registry.run(first_action, operation))
    await started.wait()
    second = asyncio.create_task(registry.run(second_action, operation))
    release.set()

    assert await first == await second
    assert calls == ["request"]


@pytest.mark.anyio
async def test_session_decision_is_only_replayed_for_the_exact_request() -> None:
    presentation = _Presentation(ApprovalDecisionKind.ALLOW_FOR_SESSION)
    core = ApprovalCore(InMemoryApprovalFactStore())
    first = await core.request(_action("first"), presentation)
    presentation.decision = ApprovalDecisionKind.DECLINE
    assert await core.request(_action("first"), presentation) == first
    second = await core.request(_action("second"), presentation)

    assert first.outcome is not None and second.outcome is not None
    assert first.outcome.decision.kind is ApprovalDecisionKind.ALLOW_FOR_SESSION
    assert second.outcome.decision.kind is ApprovalDecisionKind.DECLINE
    assert presentation.calls == 2


def _mcp_action(
    suffix: str,
    *,
    session_id: str = "session-mcp",
    environment_id: str = "workspace-write",
    connector_id: str | None = "docs-connector",
) -> McpApprovalAction:
    descriptor = McpToolDescriptor(
        server="docs",
        exposed_name="mcp__docs__lookup",
        tool_name="lookup",
        schema_fingerprint=ActionFingerprint("schema"),
        annotations=McpToolAnnotations(read_only_hint=False),
        connector_id=connector_id,
    )
    return McpApprovalAction(
        identity=ApprovalIdentity(
            session_id=session_id,
            run_id=f"run-{suffix}",
            approval_id=f"approval-{suffix}",
            action_id=f"call-{suffix}",
        ),
        execution=ExecutionIdentity(
            environment_id=environment_id,
            execution_id=f"run-{suffix}",
            tool_call_id=f"call-{suffix}",
        ),
        fingerprint=ActionFingerprint(f"action-{suffix}"),
        descriptor=descriptor,
        arguments_fingerprint=ActionFingerprint(f"arguments-{suffix}"),
    )


@pytest.mark.anyio
async def test_mcp_callback_never_reuses_session_decision_for_other_actions() -> None:
    presentation = _Presentation(ApprovalDecisionKind.ALLOW_FOR_SESSION)
    core = ApprovalCore(InMemoryApprovalFactStore())
    for action in (
        _mcp_action("first"),
        _mcp_action("other-arguments"),
        _mcp_action("other-environment", environment_id="full-access"),
        _mcp_action("other-connector", connector_id="other"),
        _mcp_action("other-session", session_id="session-other"),
    ):
        fact = await core.request(action, presentation)
        assert fact.outcome is not None
        assert fact.outcome.source is ApprovalDecisionSource.USER
        assert fact.outcome.decision.kind is ApprovalDecisionKind.ALLOW_FOR_SESSION
    assert presentation.calls == 5


@pytest.mark.anyio
async def test_sqlite_fact_store_preserves_first_terminal_decision(tmp_path) -> None:
    store = SQLiteApprovalFactStore(tmp_path / "approvals.sqlite3")
    action = _action("sqlite")
    await store.record_requested(action)

    decision = ApprovalDecision(
        kind=ApprovalDecisionKind.DECLINE,
        action_fingerprint=action.fingerprint,
    )
    resolved = await store.resolve(
        action.identity,
        decision,
        source=ApprovalDecisionSource.USER,
        reason=ApprovalResolutionReason.USER,
        resolved_at=30.0,
    )
    loaded = await store.find(action.identity)

    assert loaded == resolved
    assert loaded is not None and loaded.version == 1
    assert await store.resolve(
        action.identity,
        decision,
        source=ApprovalDecisionSource.USER,
        reason=ApprovalResolutionReason.USER,
        resolved_at=31.0,
    ) == resolved

    with pytest.raises(ValueError, match="already terminal"):
        await store.resolve(
            action.identity,
            ApprovalDecision(
                kind=ApprovalDecisionKind.CANCEL,
                action_fingerprint=action.fingerprint,
            ),
            source=ApprovalDecisionSource.USER,
            reason=ApprovalResolutionReason.USER,
            resolved_at=32.0,
        )
