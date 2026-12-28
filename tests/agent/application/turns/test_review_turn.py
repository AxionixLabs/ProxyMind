# -*- coding: utf-8 -*-

import pytest

from agent.application.turns.reviews import (
    create_review_command,
    review_request_hint,
    review_target_hint,
)
from protocol.schema.review import (
    ReviewBaseBranchTarget,
    ReviewCommitTarget,
    ReviewCustomTarget,
    ReviewUncommittedTarget,
)

CID = "cid_demo_12345678"
SID = "sid_demo_x_abcdef"
TURN_ID = "turn_review_01"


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
        environment_snapshot={"platform": "test"},
    )


def test_review_freezes_only_local_target_and_session_coordinates() -> None:
    command = _command()
    assert command.request.to_dict() == {
        "cid": CID, "sid": SID, "turn_id": TURN_ID,
        "session_mode": "existing",
        "target": {"type": "custom", "instructions": "Focus on lifecycle correctness."},
    }
    assert command.environment_snapshot_value() == {"platform": "test"}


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
