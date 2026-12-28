# -*- coding: utf-8 -*-

import pytest

from agent.application.approvals.coordinator import ApprovalCoordinator
from agent.application.approvals.legacy import DomainApprovalCoordinator
from agent.application.approvals.fingerprints import approval_action_fingerprint
from agent.domain.approvals import (
    ApprovalActionKind,
    ApprovalReviewIdentity,
    ApprovalReviewRecord,
    ApprovalReviewRiskLevel,
    ApprovalReviewStatus,
    ApprovalReviewUserAuthorization,
)
from agent.stores.approvals.facts import SQLiteApprovalFactStore
from agent.stores.approvals.grants import InMemorySessionGrantStore


class _Interaction:
    approval_source = "user"

    def __init__(self, decision: str = "acceptForSession") -> None:
        self.decision = decision
        self.calls: list[str] = []

    async def begin_approval_session(self) -> None:
        return None

    def approval_snapshot_changed(self, snapshot) -> None:
        return None

    async def present_approval(self, request):
        self.calls.append(request.key.request_id)
        return self.decision

    async def end_approval_session(self) -> None:
        return None


def _payload(run_id: str, approval_id: str) -> dict[str, object]:
    return {
        "session_id": "session-bridge",
        "run_id": run_id,
        "approval_id": approval_id,
        "call_id": f"call-{approval_id}",
        "kind": "command",
        "tool": "exec_command",
        "command": ["echo", "bridge"],
        "cwd": "D:/workspace",
        "available_decisions": ["accept", "acceptForSession", "decline"],
    }


@pytest.mark.anyio
async def test_legacy_requests_are_recorded_by_typed_core(tmp_path) -> None:
    interaction = _Interaction()
    bridge = DomainApprovalCoordinator(
        ApprovalCoordinator(interaction),
        fact_store=SQLiteApprovalFactStore(tmp_path / "approvals.sqlite3"),
        grant_store=InMemorySessionGrantStore(),
    )

    first = await bridge.request_outcome(_payload("run-1", "approval-1"))
    second = await bridge.request_outcome(_payload("run-1", "approval-1"))

    assert first.decision == "acceptForSession"
    assert second.decision == "acceptForSession"
    assert interaction.calls == ["approval-1"]

    await bridge.close()


@pytest.mark.anyio
async def test_legacy_session_grant_skips_card_for_later_run(tmp_path) -> None:
    interaction = _Interaction()
    bridge = DomainApprovalCoordinator(
        ApprovalCoordinator(interaction),
        fact_store=SQLiteApprovalFactStore(tmp_path / "approvals.sqlite3"),
        grant_store=InMemorySessionGrantStore(),
    )

    first = await bridge.request_outcome(_payload("run-1", "approval-1"))
    second = await bridge.request_outcome(_payload("run-2", "approval-2"))

    assert first.decision == "acceptForSession"
    assert second.decision == "acceptForSession"
    assert interaction.calls == ["approval-1"]

    await bridge.close()


@pytest.mark.anyio
async def test_protocol_review_result_uses_typed_core_without_showing_card(
    tmp_path,
) -> None:
    interaction = _Interaction("decline")
    bridge = DomainApprovalCoordinator(
        ApprovalCoordinator(interaction),
        fact_store=SQLiteApprovalFactStore(tmp_path / "approvals.sqlite3"),
        grant_store=InMemorySessionGrantStore(),
    )
    await bridge.record_review(ApprovalReviewRecord(
        identity=ApprovalReviewIdentity(
            session_id="session-bridge",
            run_id="run-1",
            review_id="review-1",
            approval_id="approval-1",
            action_id="call-approval-1",
            target_item_id="call-approval-1",
            action_kind=ApprovalActionKind.COMMAND,
        ),
        action_fingerprint=approval_action_fingerprint(
            _payload("run-1", "approval-1"),
            "command",
        ),
        status=ApprovalReviewStatus.APPROVED,
        event_seq=2,
        presentation_epoch=1,
        started_at_ms=100,
        completed_at_ms=150,
        risk_level=ApprovalReviewRiskLevel.LOW,
        user_authorization=ApprovalReviewUserAuthorization.HIGH,
        rationale="The action is limited to a harmless local command.",
    ))

    outcome = await bridge.request_outcome(_payload("run-1", "approval-1"))

    assert outcome.decision == "accept"
    assert outcome.source == "auto_review"
    assert interaction.calls == []
    await bridge.close()


@pytest.mark.anyio
@pytest.mark.parametrize("decision", ["accept", "cancel"])
async def test_native_mcp_approval_is_for_one_request_only(tmp_path, decision):
    interaction = _Interaction(decision)
    bridge = DomainApprovalCoordinator(
        ApprovalCoordinator(interaction),
        fact_store=SQLiteApprovalFactStore(tmp_path / "approvals.sqlite3"),
        grant_store=InMemorySessionGrantStore(),
    )
    for identity in ("first", "second"):
        outcome = await bridge.request_outcome({
            "id": identity, "request_id": identity, "call_id": identity, "turn_id": "turn",
            "kind": "mcp_tool_call", "server": "sample", "tool_name": "ping",
            "tool": "mcp__sample__ping", "arguments": {"value": "same"},
            "available_decisions": ["accept", "cancel"], "risk": "local_policy",
        })
        assert outcome.decision == decision
    assert interaction.calls == ["first", "second"]
    await bridge.close()
