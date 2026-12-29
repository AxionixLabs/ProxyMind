# -*- coding: utf-8 -*-

import pytest

from protocol.schema.review import (
    ReviewBaseBranchTarget,
    ReviewCommitTarget,
    ReviewCustomTarget,
    ReviewUncommittedTarget,
    parse_review_target,
)

FULL_SHA = "a" * 40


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


def test_review_target_uses_default_commit_title() -> None:
    assert parse_review_target({"type": "commit", "sha": FULL_SHA}) == ReviewCommitTarget(FULL_SHA)


@pytest.mark.parametrize(
    "branch",
    (".", "../main", "/main", "main..next", "main.lock", "main branch"),
)
def test_base_branch_rejects_invalid_git_refs(branch: str) -> None:
    with pytest.raises(ValueError, match="branch is invalid"):
        ReviewBaseBranchTarget(branch)


def test_review_target_rejects_unknown_fields() -> None:
    with pytest.raises(ValueError, match="unknown fields"):
        parse_review_target({"type": "custom", "instructions": "review", "legacy": True})
