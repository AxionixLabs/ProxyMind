# -*- coding: utf-8 -*-

import asyncio
import json
import sqlite3
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from agent.adapters.turns.review import ReviewCommandExecutor
from agent.application.turns.commands import TurnApplication
from agent.application.turns.run_result import RunResult
from agent.harness.sessions.owner import SessionRuntimeOwner
from agent.ports import (
    ModelCapabilityError,
    RunPersistenceConflict,
)
from agent.ports.conversation import LocalSessionsPort
from agent.protocol import (
    ReviewIntent,
    RunEvent,
    SubmitReviewCommand,
    parse_run_command,
)
from agent.protocol.commands import command_fingerprint
from agent.stores import SQLiteRunStore
from protocol.schema.review import ReviewCustomTarget

CID = "cid_demo_12345678"
SID = "sid_demo_x_abcdef"
TURN_ID = "turn_review_01"


def _request() -> ReviewIntent:
    return ReviewIntent(
        session_mode="existing",
        cid=CID,
        sid=SID,
        turn_id=TURN_ID,
        target=ReviewCustomTarget("Review the current changes.").request_payload(),
    )


def _command(
    *,
    command_id: str = "command-review",
    idempotency_key: str = "intent-review",
) -> SubmitReviewCommand:
    """构造具有稳定本地身份的 Review Run 命令。"""
    return SubmitReviewCommand.create(
        command_id=command_id,
        session_id="session-review",
        run_id="run-review",
        idempotency_key=idempotency_key,
        request=_request(),
        environment_snapshot={
            "snapshot_id": "envsnap-review",
            "workspace": {"root": "D:/workspace"},
        },
    )


def _event(
    command: SubmitReviewCommand,
    sequence: int,
    kind: str,
    status: str,
) -> RunEvent:
    """构造用于直接存储测试的连续 Run 事件。"""
    return RunEvent.create(
        sequence=sequence,
        session_id=command.session_id,
        run_id=command.run_id,
        kind=kind,
        payload={"status": status},
        causation_id=command.command_id,
    )


async def _append_started(
    store: SQLiteRunStore,
    command: SubmitReviewCommand,
) -> None:
    """提交一项可以冻结远端请求的 running Run。"""
    await store.append_event(
        command,
        _event(command, 1, "run_queued", "queued"),
    )
    await store.append_event(
        command,
        _event(command, 2, "run_started", "running"),
    )


@pytest.mark.anyio
@pytest.mark.parametrize("corrupt", [False, True])
async def test_upgrade_preserves_review_identity_and_rolls_back_on_conflict(tmp_path, corrupt):
    path = tmp_path / "runtime.db"
    command = _command()
    store = SQLiteRunStore(path)
    await _append_started(store, command)
    legacy = command.to_dict()
    legacy["trace_context"] = {}
    legacy["payload"]["request"].update({
        "delivery": "inline", "request_id": "review_old",
        "workspace": {"source": "client", "patch": "", "files": []},
        "execution": {"tools": [], "llm_conf": {"primary": {"model": "old-model"}}},
    })
    old_stamp = command_fingerprint(legacy)
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=6")
        db.execute("UPDATE run_snapshots SET command_json=?, fingerprint=?", (json.dumps(legacy), old_stamp))
        db.execute("UPDATE run_outbox SET fingerprint=?", ("invalid" if corrupt else old_stamp,))
        receipt = db.execute("SELECT effect_id, status, attempt_count FROM run_outbox").fetchone()
    if corrupt:
        with pytest.raises(RunPersistenceConflict, match="outbox mismatch"):
            await store.recover_session(command.session_id)
    else:
        (snapshot,) = await store.recover_session(command.session_id)
        assert snapshot.command == command
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == (6 if corrupt else 8)
        data, stamp = db.execute("SELECT command_json, fingerprint FROM run_snapshots").fetchone()
        assert json.loads(data) == (legacy if corrupt else command.to_dict())
        assert stamp == (old_stamp if corrupt else command.fingerprint())
        assert db.execute("SELECT effect_id, status, attempt_count FROM run_outbox").fetchone() == receipt


def test_review_command_freezes_round_trips_and_keeps_fingerprint() -> None:
    """确保 Review 命令的请求与环境可精确恢复。"""
    environment = {
        "snapshot_id": "envsnap-review",
        "workspace": {"root": "D:/workspace"},
    }
    command = SubmitReviewCommand.create(
        command_id="command-review",
        session_id="session-review",
        run_id="run-review",
        request=_request(),
        environment_snapshot=environment,
    )
    environment["workspace"]["root"] = "D:/changed"

    restored = parse_run_command(command.to_dict())

    assert restored == command
    assert restored.fingerprint() == command.fingerprint()
    assert command.environment_snapshot_value() == {
        "snapshot_id": "envsnap-review",
        "workspace": {"root": "D:/workspace"},
    }
    assert restored.request.to_dict() == command.request.to_dict()


@pytest.mark.anyio
async def test_review_executor_persists_command_before_local_operation(
    tmp_path: Path,
) -> None:
    """确保 Review 审查操作只在冻结请求入账后开始。"""
    store = SQLiteRunStore(tmp_path / "runtime.db")
    application: TurnApplication[RunResult] = TurnApplication(
        store,
        runtime_factory=SessionRuntimeOwner,
    )
    command = _command()

    async def operation(request, environment_snapshot) -> RunResult:
        (persisted,) = await store.recover_session(command.session_id)
        assert persisted.command == command
        assert request == command.request
        assert environment_snapshot == command.environment_snapshot_value()
        return RunResult(status="completed")

    executor = ReviewCommandExecutor(
        operation,
    )
    result = await application.submit(command, executor)
    await application.close()

    assert result.projection.status == "completed"
    assert [event.kind for event in result.events] == [
        "run_queued",
        "run_started",
        "run_completed",
    ]


@pytest.mark.anyio
async def test_review_unknown_submission_survives_restart_for_recovery(
    tmp_path: Path,
) -> None:
    """确保未知提交不会被记为失败或重新创建。"""
    db_path = tmp_path / "runtime.db"
    store = SQLiteRunStore(db_path)
    application: TurnApplication[RunResult] = TurnApplication(
        store,
        runtime_factory=SessionRuntimeOwner,
    )
    command = _command()

    async def operation(_request, _environment_snapshot) -> RunResult:
        raise ModelCapabilityError(
            "review_submission_unknown",
            "connection lost",
            retryable=True,
            details={"submission_unknown": True},
        )

    with pytest.raises(ModelCapabilityError):
        await application.submit(
            command,
            ReviewCommandExecutor(
                operation,
            ),
        )
    await application.close()

    restarted = SQLiteRunStore(db_path)
    recoveries = await restarted.recover_session(command.session_id)

    assert len(recoveries) == 1
    assert recoveries[0].status.value == "reconciliation_required"
    assert recoveries[0].command == command
    assert recoveries[0].command.request == command.request


@pytest.mark.anyio
async def test_review_client_exit_preserves_frozen_recovery_after_restart(
    tmp_path: Path,
) -> None:
    """确保内核启动后的客户端退出不会丢失 Review 恢复身份。"""
    db_path = tmp_path / "runtime.db"
    store = SQLiteRunStore(db_path)
    application: TurnApplication[RunResult] = TurnApplication(
        store,
        runtime_factory=SessionRuntimeOwner,
    )
    command = _command()
    kernel_started = asyncio.Event()

    async def operation(_request, _environment_snapshot) -> RunResult:
        kernel_started.set()
        await asyncio.Future()
        raise AssertionError("unreachable")

    running = asyncio.create_task(application.submit(
        command,
        ReviewCommandExecutor(
            operation,
        ),
    ))
    await kernel_started.wait()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    await application.close()

    restarted = SQLiteRunStore(db_path)
    recoveries = await restarted.recover_session(command.session_id)

    assert len(recoveries) == 1
    assert recoveries[0].status.value == "reconciliation_required"
    assert recoveries[0].command == command
    assert recoveries[0].command.request == command.request


@pytest.mark.anyio
async def test_review_session_deduplicates_repeated_command() -> None:
    """确保相同幂等意图在 Session 内只执行一次。"""
    first = _command(command_id="command-review-first")
    duplicate = _command(command_id="command-review-retry")
    calls: list[str] = []

    async def execute(_command) -> RunResult:
        calls.append("execute")
        await asyncio.sleep(0)
        return RunResult(status="completed")

    application: TurnApplication[RunResult] = TurnApplication(
        runtime_factory=SessionRuntimeOwner,
    )
    first_result, duplicate_result = await asyncio.gather(
        application.submit(first, execute),
        application.submit(duplicate, execute),
    )
    await application.close()

    assert calls == ["execute"]
    assert duplicate_result.value is first_result.value


@pytest.mark.anyio
async def test_queued_review_recovery_preserves_exact_command_for_redispatch(
    tmp_path: Path,
) -> None:
    """确保执行前退出不会把冻结 Review 降级成普通输入草稿。"""
    store = SQLiteRunStore(tmp_path / "runtime.db")
    command = _command()
    await store.append_event(
        command,
        _event(command, 1, "run_queued", "queued"),
    )
    application: TurnApplication[RunResult] = TurnApplication(
        store,
        runtime_factory=SessionRuntimeOwner,
    )
    protocol_client = AsyncMock(spec=LocalSessionsPort)

    recovery = await application.reconcile_local_session(
        command.session_id,
        protocol_client,
    )
    await application.close()

    assert recovery.redispatch_reviews == (command,)
    assert recovery.restore_commands == ()
    assert recovery.resolved_run_ids == ()
    assert recovery.pending[0].command == command
    protocol_client.reconcile_turn.assert_not_awaited()
