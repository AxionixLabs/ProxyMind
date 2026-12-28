# -*- coding: utf-8 -*-

import pytest

from protocol.schema.review import (
    ReviewBaseBranchTarget,
    ReviewCommitTarget,
    ReviewCustomTarget,
    ReviewUncommittedTarget,
    parse_review_output,
    parse_review_target,
)
from protocol.schema.stream_events import (
    ReviewCancelledEvent,
    ReviewCompletedEvent,
    ReviewFailedEvent,
    ReviewReconciliationRequiredEvent,
    ReviewStartedEvent,
    parse_stream_event,
)

CID = "cid_demo_12345678"
SID = "sid_demo_x_abcdef"
TURN_ID = "turn_review_01"
FULL_SHA = "a" * 40


def _output() -> dict:
    """构造合法 ReviewOutput wire 对象。"""
    return {
        "findings": [{
            "title": "Reject stale event",
            "body": "The event can overwrite the active projection.",
            "confidence_score": 0.95,
            "priority": 1,
            "code_location": {
                "path": "agent/runtime.py",
                "line_range": {"start": 10, "end": 12},
            },
        }],
        "overall_correctness": "incorrect",
        "overall_explanation": "One lifecycle issue remains.",
        "overall_confidence_score": 0.9,
    }


def _event(event_type: str, **fields) -> dict:
    """构造带 Canonical Item 投影的 Review 事件。"""
    status = {
        "review.started": "in_progress",
        "review.completed": "completed",
        "review.failed": "failed",
        "review.cancelled": "cancelled",
        "review.reconciliation_required": "reconciliation_required",
    }[event_type]
    return {
        "type": event_type,
        "proto": "runtime.v1",
        "cid": CID,
        "sid": SID,
        "turn_id": TURN_ID,
        "event_seq": 2,
        "presentation_epoch": 1,
        "item_id": f"{TURN_ID}:review",
        "item_kind": "review",
        "item_status": status,
        "review_item_id": f"{TURN_ID}:review",
        "status": status,
        **fields,
    }


@pytest.mark.parametrize(
    ("target", "expected"),
    (
        (ReviewUncommittedTarget(), {"type": "uncommitted_changes"}),
        (
            ReviewBaseBranchTarget(" main "),
            {
                "type": "base_branch",
                "branch": "main",
                "merge_base_sha": None,
            },
        ),
        (
            ReviewCommitTarget("A" * 40, " title "),
            {"type": "commit", "sha": FULL_SHA, "title": "title"},
        ),
        (
            ReviewCustomTarget("  first\nsecond  "),
            {"type": "custom", "instructions": "first\nsecond"},
        ),
    ),
)
def test_review_targets_round_trip(target, expected) -> None:
    assert target.request_payload() == expected
    assert parse_review_target(expected) == target


def test_review_target_and_output_defaults() -> None:
    commit = parse_review_target({"type": "commit", "sha": FULL_SHA})
    output_payload = _output()
    del output_payload["findings"]
    output = parse_review_output(output_payload)

    assert commit == ReviewCommitTarget(FULL_SHA)
    assert output.findings == ()


@pytest.mark.parametrize(
    "branch",
    (".", "../main", "/main", "main..next", "main.lock", "main branch"),
)
def test_base_branch_rejects_invalid_git_refs(branch: str) -> None:
    with pytest.raises(ValueError, match="branch is invalid"):
        ReviewBaseBranchTarget(branch)


@pytest.mark.parametrize(
    ("parser", "payload"),
    (
        (
            parse_review_target,
            {"type": "custom", "instructions": "review", "legacy": True},
        ),
        (
            parse_review_output,
            {**_output(), "summary": "legacy"},
        ),
    ),
)
def test_review_protocol_objects_reject_unknown_fields(parser, payload) -> None:
    with pytest.raises(ValueError, match="unknown fields"):
        parser(payload)


def test_review_output_is_strictly_typed_and_normalized() -> None:
    output = parse_review_output(_output())

    assert output.overall_explanation == "One lifecycle issue remains."
    assert output.findings[0].code_location.path == "agent/runtime.py"
    assert output.payload() == _output()

    invalid = _output()
    invalid["findings"][0]["priority"] = True
    with pytest.raises(TypeError, match="priority"):
        parse_review_output(invalid)


def test_review_events_are_strictly_typed() -> None:
    started = parse_stream_event(_event(
        "review.started",
        target={"type": "uncommitted_changes"},
        workspace_revision="sha256:" + "a" * 64,
        prompt_version="review/1",
    ))
    completed = parse_stream_event(_event("review.completed", output=_output()))
    failed = parse_stream_event(_event("review.failed", error="provider failed"))
    cancelled = parse_stream_event(_event("review.cancelled", reason="interrupted"))
    reconciliation = parse_stream_event(_event(
        "review.reconciliation_required",
        effect_id="effect_review_01",
        error="effect result is unknown",
    ))

    assert isinstance(started, ReviewStartedEvent)
    assert isinstance(completed, ReviewCompletedEvent)
    assert completed.output.findings[0].priority == 1
    assert isinstance(failed, ReviewFailedEvent)
    assert failed.output_preview == ""
    assert isinstance(cancelled, ReviewCancelledEvent)
    assert isinstance(reconciliation, ReviewReconciliationRequiredEvent)


@pytest.mark.parametrize(
    "mutation",
    (
        {"item_id": "another-review"},
        {"status": "completed"},
        {"prompt_version": "review/2"},
        {"legacy": True},
    ),
)
def test_review_started_rejects_identity_status_version_and_unknown_fields(
    mutation: dict,
) -> None:
    payload = _event(
        "review.started",
        target={"type": "uncommitted_changes"},
        workspace_revision="sha256:" + "a" * 64,
        prompt_version="review/1",
    )
    payload.update(mutation)

    with pytest.raises(ValueError):
        parse_stream_event(payload)
