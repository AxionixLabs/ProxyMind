import asyncio
import json
import multiprocessing
import os
import sqlite3
import typing
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from agent.ports import (
    RunPersistence,
    RunPersistenceConflict,
    RunRecoveryRequired,
    RunSnapshot,
)
from agent.composition import open_turn_application
from agent.ports.conversation import ConfirmedTurn
from agent.domain import RecoveryAction
from agent.harness.sessions.loop import SessionLoop
from agent.protocol import (
    RunEvent,
    SubmitTurnCommand,
    TurnCoordinates,
)
from agent.protocol.commands import command_fingerprint
from agent.stores import SQLiteRunStore
from infrastructure.config.runtime_paths import (
    agent_graph_db_path,
    agent_runtime_db_path,
    effect_journal_db_path,
    conversation_history_db_path,
)
from agent.application.config.session_identity import derive_local_session_id


@dataclass(frozen=True, slots=True)
class _Result:
    status: str = "completed"

    def to_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "assistant_text": "final answer",
            "tool_results": [{"call_id": "call-1", "ok": True}],
            "approval_decisions": [{"approval_id": "approval-1", "decision": "accept"}],
            "evidence_references": [{"path": "report.json", "sha256": "a" * 64}],
            "usage": {},
            "error": None,
            "exit_code": 0,
        }


def _command(
    *,
    session_id: str = "session-durable",
    run_id: str = "run-durable",
    command_id: str = "command-durable",
    environment_snapshot: dict[str, object] | None = None,
    coordinates: TurnCoordinates | None = None,
) -> SubmitTurnCommand:
    return SubmitTurnCommand.create(
        session_id=session_id,
        run_id=run_id,
        command_id=command_id,
        idempotency_key=f"intent-{run_id}",
        message="inspect",
        environment_snapshot=environment_snapshot,
        coordinates=coordinates,
    )


def _event(
    command: SubmitTurnCommand,
    sequence: int,
    kind: str,
    status: str,
    *,
    payload: dict[str, object] | None = None,
) -> RunEvent:
    return RunEvent.create(
        sequence=sequence,
        session_id=command.session_id,
        run_id=command.run_id,
        kind=kind,
        payload=payload or {"status": status},
        causation_id=command.command_id,
    )


async def _append_started(
    store: SQLiteRunStore,
    command: SubmitTurnCommand,
) -> None:
    await store.append_event(command, _event(command, 1, "run_queued", "queued"))
    await store.append_event(command, _event(command, 2, "run_started", "running"))


@pytest.mark.anyio
async def test_run_store_commits_terminal_result_once_in_event(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    application = open_turn_application(db_path)
    command = _command()

    async def execute(_request: SubmitTurnCommand) -> _Result:
        return _Result()

    result = await application.submit(command, execute)
    events = await application.events(command.run_id)
    await application.close()

    assert result.projection.status == "completed"
    assert [event.sequence for event in events] == [1, 2, 3]
    assert events[-1].to_dict()["payload"]["result"] == _Result().to_dict()

    with sqlite3.connect(db_path) as connection:
        assert "result_json" not in {row[1] for row in connection.execute("PRAGMA table_info(run_outbox)")}
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='run_facts'").fetchone()
        assert connection.execute("SELECT count(*) FROM run_events WHERE event_json LIKE '%final answer%'").fetchone() == (1,)
        snapshot = connection.execute(
            "SELECT status, sequence, snapshot_version, effect_status FROM run_snapshots"
        ).fetchone()
        outbox = connection.execute(
            "SELECT status, attempt_count, fingerprint, replay FROM run_outbox"
        ).fetchone()
        schema_version = connection.execute("PRAGMA user_version").fetchone()[0]
    assert snapshot == ("completed", 3, 1, "committed")
    assert outbox is not None
    assert outbox[0:2] == ("committed", 1)
    assert len(outbox[2]) == 64
    assert outbox[3] == "manual"
    assert schema_version == 9


@pytest.mark.anyio
@pytest.mark.parametrize("version", [1, 2, 5, 7])
async def test_upgrade_discards_request_cache_and_preserves_running_turn(tmp_path, version):
    path = tmp_path / "runtime.db"
    store = SQLiteRunStore(path)
    command = _command(coordinates=TurnCoordinates("cid", "sid", "turn"))
    await _append_started(store, command)
    before = await store.load_events(command.run_id)
    with sqlite3.connect(path) as connection:
        legacy = command.to_dict()
        legacy["trace_context"] = {"remote_turn": legacy["coordinates"]}
        del legacy["coordinates"]
        legacy["payload"]["extras"] = {"turn_id": "turn"}
        fingerprint = command_fingerprint(legacy)
        connection.execute("UPDATE run_snapshots SET command_json=?, fingerprint=?", (json.dumps(legacy), fingerprint))
        connection.execute("UPDATE run_outbox SET fingerprint=?", (fingerprint,))
        if 1 < version <= 5:
            connection.execute("CREATE TABLE run_remote_requests(request_json TEXT)")
            connection.execute("INSERT INTO run_remote_requests VALUES ('obsolete')")
        connection.execute(f"PRAGMA user_version={version}")

    reopened = SQLiteRunStore(path)
    assert await reopened.load_events(command.run_id) == before
    (snapshot,) = await reopened.recover_session(command.session_id)
    assert snapshot.command == command
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (9,)
        assert connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name='run_remote_requests'"
        ).fetchone() is None
        assert connection.execute("SELECT run_id FROM run_outbox").fetchone() == (command.run_id,)


def _exit_during_upgrade(path: Path) -> None:
    class InterruptedUpgrade(SQLiteRunStore):
        @staticmethod
        def _upgrade_results(connection: sqlite3.Connection) -> None:
            SQLiteRunStore._upgrade_results(connection)
            os._exit(73)

    asyncio.run(InterruptedUpgrade(path).recover_session("session"))


@pytest.mark.anyio
@pytest.mark.runtime_fault
@pytest.mark.parametrize("fault", ["process_exit", "sqlite_error", "orphan_resolution"])
async def test_upgrade_keeps_recovery_decision_without_terminal_copies(tmp_path: Path, fault: str) -> None:
    path = tmp_path / "runtime.db"
    store = SQLiteRunStore(path)
    finished = _command()
    resolved = _command(run_id="recovered", command_id="recovery")
    await _append_started(store, finished)
    await store.append_event(finished, _event(
        finished, 3, "run_completed", "completed", payload={"status": "completed", "result": _Result().to_dict()},
    ))
    await _append_started(store, resolved)
    decision = await store.resolve_recovery(
        resolved.run_id, request_id="decision", resolution="committed", result_payload={"turn_id": "recovered"},
    )
    events = await store.load_events(finished.run_id)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE run_facts(run_id TEXT, kind TEXT, position INTEGER, payload_json TEXT, created_at TEXT,
                PRIMARY KEY(run_id, kind, position), FOREIGN KEY(run_id) REFERENCES run_snapshots(run_id));
            INSERT INTO run_facts SELECT run_id,'recovery_resolution',0,recovery_json,updated_at
                FROM run_snapshots WHERE recovery_json IS NOT NULL;
            ALTER TABLE run_snapshots DROP COLUMN recovery_json;
            ALTER TABLE run_outbox ADD COLUMN result_json TEXT;
            PRAGMA user_version=8;
        """)
        payload = json.dumps(_Result().to_dict())
        db.execute("UPDATE run_outbox SET result_json=? WHERE run_id=?", (payload, finished.run_id))
        db.execute("INSERT INTO run_facts VALUES (?, 'final_result', 0, ?, '')", (finished.run_id, payload))
    if fault == "process_exit":
        process = multiprocessing.get_context("spawn").Process(target=_exit_during_upgrade, args=(path,))
        process.start()
        try:
            process.join(timeout=20)
            assert process.exitcode == 73
        finally:
            if process.is_alive():
                process.terminate()
                process.join()
            process.close()
    elif fault == "sqlite_error":
        with sqlite3.connect(path) as db:
            db.execute("CREATE INDEX interrupt_upgrade ON run_outbox (result_json)")
        with pytest.raises(sqlite3.OperationalError):
            await store.recover_session(resolved.session_id)
        with sqlite3.connect(path) as db:
            db.execute("DROP INDEX interrupt_upgrade")
    else:
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO run_facts VALUES ('orphan', 'recovery_resolution', 0, '{}', '')")
        with pytest.raises(RunPersistenceConflict, match="no matching snapshot"):
            await store.recover_session(resolved.session_id)
        with sqlite3.connect(path) as db:
            db.execute("DELETE FROM run_facts WHERE run_id = 'orphan'")
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (8,)
        assert "recovery_json" not in {row[1] for row in db.execute("PRAGMA table_info(run_snapshots)")}
        assert db.execute("SELECT count(*) FROM run_facts").fetchone() == (2,)
        assert db.execute("SELECT result_json FROM run_outbox WHERE run_id=?", (finished.run_id,)).fetchone() == (payload,)
    reopened = SQLiteRunStore(path)
    assert await reopened.recover_session(resolved.session_id) == ()
    assert await reopened.load_events(finished.run_id) == events
    assert await reopened.resolve_recovery(
        resolved.run_id, request_id="decision", resolution="committed", result_payload={"turn_id": "recovered"},
    ) == decision
    with pytest.raises(RunPersistenceConflict, match="conflicts"):
        await reopened.resolve_recovery(
            resolved.run_id, request_id="decision", resolution="committed", result_payload={"turn_id": "different"},
        )
    with sqlite3.connect(path) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='run_facts'").fetchone()
        assert "result_json" not in {row[1] for row in db.execute("PRAGMA table_info(run_outbox)")}
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.anyio
async def test_resolved_queue_entry_cannot_be_redispatched_or_advanced(tmp_path):
    path = tmp_path / "runtime.db"
    store = SQLiteRunStore(path)
    command = _command()
    queued = _event(command, 1, "run_queued", "queued")
    await store.append_event(command, queued)
    await store.resolve_recovery(command.run_id, request_id="restore", resolution="not_executed")
    snapshot = await store.find_run(command)
    assert snapshot is not None and snapshot.recovery_action is None
    await store.append_event(command, queued)
    with pytest.raises(RunPersistenceConflict, match="resolved run"):
        await store.append_event(command, _event(command, 2, "run_started", "running"))
    application = open_turn_application(path)
    executor = AsyncMock()
    try:
        with pytest.raises(RunPersistenceConflict, match="cannot be redispatched"):
            await application.submit(command, executor)
        executor.assert_not_awaited()
    finally:
        await application.close()


@pytest.mark.anyio
async def test_queued_run_is_safely_redispatched_after_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"
    store = SQLiteRunStore(db_path)
    original_environment = {
        "snapshot_id": "envsnap_before_restart",
        "workspace": {"root": str(tmp_path)},
    }
    original = _command(environment_snapshot=original_environment)
    await store.append_event(
        original,
        _event(original, 1, "run_queued", "queued"),
    )

    original_environment["workspace"]["root"] = "changed-after-queue"
    retry = _command(
        command_id="command-retry",
        environment_snapshot={
            "snapshot_id": "envsnap_before_restart",
            "workspace": {"root": str(tmp_path)},
        },
    )
    application = open_turn_application(db_path)
    calls: list[tuple[str, dict[str, object] | None]] = []

    async def execute(request: SubmitTurnCommand) -> _Result:
        calls.append((
            request.command_id,
            request.environment_snapshot_value(),
        ))
        return _Result()

    result = await application.submit(retry, execute)
    await application.close()

    assert calls == [(
        original.command_id,
        {
            "snapshot_id": "envsnap_before_restart",
            "workspace": {"root": str(tmp_path)},
        },
    )]
    assert result.events[0].kind == "run_queued"
    assert [event.sequence for event in result.events] == [1, 2, 3]


@pytest.mark.anyio
async def test_running_run_requires_reconciliation_and_is_not_redispatched(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    store = SQLiteRunStore(db_path)
    command = _command()
    await _append_started(store, command)
    application = open_turn_application(db_path)
    calls: list[str] = []

    async def execute(_request: SubmitTurnCommand) -> _Result:
        calls.append("called")
        return _Result()

    recoveries = await application.recover_session(command.session_id)
    with pytest.raises(RunPersistenceConflict, match="cannot be redispatched"):
        await application.submit(command, execute)

    another = _command(run_id="run-another", command_id="command-another")
    with pytest.raises(RunRecoveryRequired) as caught:
        await application.submit(another, execute)
    await application.close(cancel_running=True)

    assert calls == []
    assert recoveries[0].status.value == "running"
    assert recoveries[0].recovery_action is RecoveryAction.RECONCILE
    assert caught.value.snapshots == recoveries


@pytest.mark.anyio
async def test_closing_submitted_run_preserves_recovery_gate(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"
    application = open_turn_application(db_path)
    started = asyncio.Event()
    command = _command(coordinates=TurnCoordinates("cid_test", "sid_test", "turn_test"))

    async def execute(_request: SubmitTurnCommand) -> _Result:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    submission = asyncio.create_task(application.submit(command, execute))
    await started.wait()
    await application.close(cancel_running=True)

    with pytest.raises(asyncio.CancelledError):
        await submission

    reopened = open_turn_application(db_path)
    recoveries = await reopened.recover_session(command.session_id)
    events = await reopened.events(command.run_id)
    await reopened.close()

    assert [event.kind for event in events] == [
        "run_queued",
        "run_started",
        "run_reconciliation_required",
    ]
    assert len(recoveries) == 1
    assert recoveries[0].recovery_action is RecoveryAction.RECONCILE


@pytest.mark.anyio
async def test_timeout_enters_reconciliation_instead_of_failed(tmp_path: Path) -> None:
    application = open_turn_application(tmp_path / "runtime.db")
    command = _command()

    async def execute(_request: SubmitTurnCommand) -> _Result:
        raise TimeoutError("delivery acknowledgement was not received")

    with pytest.raises(TimeoutError):
        await application.submit(command, execute)

    another = _command(run_id="run-after-timeout", command_id="command-after-timeout")
    with pytest.raises(RunRecoveryRequired):
        await application.submit(another, execute)

    events = await application.events(command.run_id)
    recoveries = await application.recover_session(command.session_id)
    await application.close()

    assert events[-1].kind == "run_reconciliation_required"
    assert recoveries[0].recovery_action is RecoveryAction.RECONCILE
    assert recoveries[0].effect_status == "reconciliation_required"


@pytest.mark.runtime_p0
@pytest.mark.runtime_fault
@pytest.mark.anyio
async def test_queued_run_waits_when_previous_run_requires_reconciliation(
    tmp_path: Path,
) -> None:
    application = open_turn_application(tmp_path / "runtime.db")
    first = _command(run_id="run-first", command_id="command-first")
    second = _command(run_id="run-second", command_id="command-second")
    third = _command(run_id="run-third", command_id="command-third")
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    queued_calls: list[str] = []

    async def execute_first(_request: SubmitTurnCommand) -> _Result:
        first_started.set()
        await release_first.wait()
        raise TimeoutError("turn outcome is unknown")

    async def execute_queued(request: SubmitTurnCommand) -> _Result:
        queued_calls.append(request.run_id)
        return _Result()

    first_task = asyncio.create_task(application.submit(first, execute_first))
    await first_started.wait()
    second_task = asyncio.create_task(application.submit(second, execute_queued))
    third_task = asyncio.create_task(application.submit(third, execute_queued))
    try:
        async with asyncio.timeout(1.0):
            while not (
                await application.events(second.run_id)
                and await application.events(third.run_id)
            ):
                await asyncio.sleep(0)

        release_first.set()
        with pytest.raises(TimeoutError, match="outcome is unknown"):
            await first_task
        with pytest.raises(RunRecoveryRequired):
            await second_task
        with pytest.raises(RunRecoveryRequired):
            await third_task

        assert queued_calls == []

        await application.resolve_recovery(
            first.run_id,
            request_id="resolve-first",
            resolution="failed",
            error="kernel turn failed",
        )
        recoveries = await application.recover_session(first.session_id)
        assert [item.command.run_id for item in recoveries] == [
            second.run_id,
            third.run_id,
        ]

        with pytest.raises(RunRecoveryRequired):
            await application.submit(third, execute_queued)
        assert queued_calls == []

        second_result = await application.submit(second, execute_queued)
        third_result = await application.submit(third, execute_queued)
        assert second_result.projection.status == "completed"
        assert third_result.projection.status == "completed"
        assert queued_calls == [second.run_id, third.run_id]
    finally:
        release_first.set()
        await application.close(cancel_running=True)


@pytest.mark.runtime_p0
@pytest.mark.runtime_fault
@pytest.mark.anyio
async def test_recovery_read_failure_keeps_persisted_queue_closed(
    tmp_path: Path,
) -> None:
    store = SQLiteRunStore(tmp_path / "runtime.db")
    persistence = AsyncMock(spec=RunPersistence)
    persistence.append_event.side_effect = store.append_event
    persistence.find_run.side_effect = store.find_run
    persistence.load_events.side_effect = store.load_events
    persistence.resolve_recovery.side_effect = store.resolve_recovery
    recovery_failures: list[bool] = [False]

    async def recover_session(session_id: str) -> tuple[RunSnapshot, ...]:
        should_fail = bool(recovery_failures and recovery_failures.pop(0))
        if should_fail:
            raise RuntimeError("recovery read failed")
        return await store.recover_session(session_id)

    persistence.recover_session.side_effect = recover_session
    first = _command(run_id="run-first", command_id="command-first")
    second = _command(run_id="run-second", command_id="command-second")
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    second_calls: list[str] = []

    async def execute_first(_request: SubmitTurnCommand) -> _Result:
        first_started.set()
        await release_first.wait()
        return _Result()

    async def execute_second(request: SubmitTurnCommand) -> _Result:
        second_calls.append(request.run_id)
        return _Result()

    session = SessionLoop[_Result](
        first.session_id,
        persistence=persistence,
    )
    first_task = asyncio.create_task(session.execute(first, execute_first))
    await first_started.wait()
    second_task = asyncio.create_task(session.execute(second, execute_second))
    try:
        async with asyncio.timeout(1.0):
            while not await store.load_events(second.run_id):
                await asyncio.sleep(0)

        recovery_failures.append(True)
        release_first.set()
        with pytest.raises(RuntimeError, match="recovery read failed"):
            await first_task
        with pytest.raises(
            RunPersistenceConflict,
            match="recovery snapshot is unavailable",
        ):
            await second_task
        assert second_calls == []

        recoveries = await session.refresh_recoveries()
        assert [item.command.run_id for item in recoveries] == [second.run_id]

        result = await session.execute(second, execute_second)
        assert result.value.status == "completed"
        assert second_calls == [second.run_id]
    finally:
        release_first.set()
        await session.close(cancel_running=True)


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["interrupted", "failed"])
async def test_local_terminal_clears_persisted_and_cached_recovery_gate(
    tmp_path: Path,
    status: typing.Literal["interrupted", "failed"],
) -> None:
    db_path = tmp_path / "runtime.db"
    store = SQLiteRunStore(db_path)
    command = _command(coordinates=TurnCoordinates("cid_test", "sid_test", "turn_local"))
    await _append_started(store, command)
    application = open_turn_application(db_path)
    blocked = _command(run_id="run-blocked", command_id="command-blocked")

    async def execute(_request: SubmitTurnCommand) -> _Result:
        return _Result()

    with pytest.raises(RunRecoveryRequired):
        await application.submit(blocked, execute)
    sessions = AsyncMock()
    assert command.coordinates is not None
    sessions.reconcile_turn.return_value = ConfirmedTurn(command.coordinates, status)

    recovery = await application.reconcile_local_session(
        command.session_id,
        sessions,
    )
    completed = await application.submit(blocked, execute)
    await application.close()

    assert recovery.pending == ()
    assert recovery.restore_commands == ()
    assert recovery.resolved_run_ids == (command.run_id,)
    assert completed.projection.status == "completed"
    with sqlite3.connect(db_path) as connection:
        saved = connection.execute("SELECT recovery_json FROM run_snapshots WHERE run_id=?", (command.run_id,)).fetchone()
        assert json.loads(saved[0])["result_payload"]["status"] == status
    sessions.reconcile_turn.assert_awaited_once_with(command.coordinates)
    assert recovery.confirmed_turns == (ConfirmedTurn(command.coordinates, status),)

@pytest.mark.anyio
async def test_queued_recovery_is_returned_for_editor_restore(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runtime.db"
    store = SQLiteRunStore(db_path)
    command = _command()
    await store.append_event(
        command,
        _event(command, 1, "run_queued", "queued"),
    )
    application = open_turn_application(db_path)
    protocol_client = AsyncMock()

    recovery = await application.reconcile_local_session(
        command.session_id,
        protocol_client,
    )
    await application.close()

    assert recovery.pending == ()
    assert recovery.restore_commands == (command,)
    assert recovery.resolved_run_ids == (command.run_id,)
    protocol_client.reconcile_turn.assert_not_awaited()


@pytest.mark.anyio
async def test_unbound_running_recovery_fails_without_persistent_gate(
    tmp_path: Path,
) -> None:
    """确保缺少轮次坐标的历史任务不会永久阻塞新输入。"""
    db_path = tmp_path / "runtime.db"
    store = SQLiteRunStore(db_path)
    command = _command()
    await _append_started(store, command)
    application = open_turn_application(db_path)
    protocol_client = AsyncMock()

    recovery = await application.reconcile_local_session(
        command.session_id,
        protocol_client,
    )
    remaining = await application.recover_session(command.session_id)
    await application.close()

    assert recovery.pending == ()
    assert recovery.restore_commands == ()
    assert recovery.resolved_run_ids == (command.run_id,)
    assert remaining == ()
    protocol_client.reconcile_turn.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kind", "status", "action"),
    (
        ("run_waiting_approval", "waiting_approval", RecoveryAction.WAIT_APPROVAL),
        ("run_waiting_effect", "waiting_effect", RecoveryAction.RECONCILE),
        ("run_paused", "paused", RecoveryAction.RESUME),
    ),
)
async def test_waiting_and_paused_states_survive_restart(
    tmp_path: Path,
    kind: str,
    status: str,
    action: RecoveryAction,
) -> None:
    store = SQLiteRunStore(tmp_path / f"{status}.db")
    command = _command(session_id=f"session-{status}", run_id=f"run-{status}")
    await _append_started(store, command)
    await store.append_event(command, _event(command, 3, kind, status))

    recovered = await store.recover_session(command.session_id)

    assert len(recovered) == 1
    assert recovered[0].status.value == status
    assert recovered[0].recovery_action is action
    assert recovered[0].sequence == 3


@pytest.mark.anyio
async def test_discontinuous_event_rolls_back_snapshot_and_outbox(
    tmp_path: Path,
) -> None:
    store = SQLiteRunStore(tmp_path / "runtime.db")
    command = _command()
    await store.append_event(command, _event(command, 1, "run_queued", "queued"))

    with pytest.raises(RunPersistenceConflict, match="not continuous"):
        await store.append_event(command, _event(command, 3, "run_started", "running"))

    recovered = await store.recover_session(command.session_id)
    events = await store.load_events(command.run_id)
    assert recovered[0].sequence == 1
    assert recovered[0].effect_status == "pending"
    assert [event.sequence for event in events] == [1]


@pytest.mark.anyio
async def test_run_identity_collision_is_reported_as_persistence_conflict(
    tmp_path: Path,
) -> None:
    store = SQLiteRunStore(tmp_path / "runtime.db")
    first = _command()
    conflicting = _command(run_id="run-conflicting")
    await store.append_event(first, _event(first, 1, "run_queued", "queued"))

    with pytest.raises(RunPersistenceConflict, match="identity or event conflicts"):
        await store.append_event(
            conflicting,
            _event(conflicting, 1, "run_queued", "queued"),
        )

    assert await store.load_events(conflicting.run_id) == ()


@pytest.mark.anyio
async def test_recovery_rejects_unknown_snapshot_version(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime.db"
    store = SQLiteRunStore(db_path)
    command = _command()
    await store.append_event(
        command,
        _event(command, 1, "run_queued", "queued"),
    )
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "UPDATE run_snapshots SET snapshot_version = 2 WHERE run_id = ?",
            (command.run_id,),
        )

    with pytest.raises(RuntimeError, match="snapshot version is unsupported"):
        await store.recover_session(command.session_id)


def test_runtime_identity_and_storage_are_isolated_from_online_and_graph_state() -> None:
    coordinates = {"cid": "cid-secret", "sid": "sid-secret"}

    first = derive_local_session_id("tui", coordinates)
    second = derive_local_session_id("tui", dict(coordinates))

    assert first == second
    assert first.startswith("tui_session_")
    assert coordinates["cid"] not in first
    assert coordinates["sid"] not in first
    assert {
        agent_runtime_db_path().name,
        agent_graph_db_path().name,
        effect_journal_db_path().name,
        conversation_history_db_path().name,
    } == {"runtime.db", "agents.db", "effects.db", "history.db"}
