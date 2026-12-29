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
