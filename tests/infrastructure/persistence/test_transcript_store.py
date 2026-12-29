# -*- coding: utf-8 -*-

import json
from datetime import datetime
from pathlib import Path

from infrastructure.persistence.transcripts import (
    ConversationTranscriptStore,
    TranscriptReader,
    TranscriptWriter,
)
from agent.ports.transcript import TranscriptSink
from agent.domain.transcripts import (
    TranscriptActor,
    TranscriptEntry,
    TranscriptReplay,
)
from protocol.schema.identifiers import new_cid, new_sid


def test_store_uses_session_creation_date_and_stable_path(tmp_path) -> None:
    session_id = new_sid(new_cid())
    store = ConversationTranscriptStore(tmp_path / "sessions")

    first = Path(store.path_for_session(session_id))
    second = Path(store.path_for_session(session_id))

    created_at = datetime.fromtimestamp(
        int(session_id.split("_")[2], 36) / 1000
    ).astimezone()
    expected_parent = (
        tmp_path
        / "sessions"
        / created_at.strftime("%Y")
        / created_at.strftime("%m")
        / created_at.strftime("%d")
    )

    assert first == second
    assert first.parent == expected_parent
    assert first.name == f"session-{session_id}.jsonl"
    assert first.exists()


def test_writer_appends_events_with_current_top_level_fields(tmp_path) -> None:
    session_id = new_sid(new_cid())
    store = ConversationTranscriptStore(tmp_path / "sessions")
    path = store.path_for_session(session_id)
    writer = store.writer(
        path,
        session_id=session_id,
        turn_id="turn_test",
    )

    writer.open()
    writer.append(
        "message.created",
        actor="user",
        payload={"content": "hello"},
    )
    writer.append(
        "tool.completed",
        actor="tool",
        payload={"ok": True, "score": float("nan")},
    )
    writer.close()

    entries = [
        json.loads(line)
        for line in Path(path).read_text(encoding="utf-8").splitlines()
    ]

    assert [entry["event"] for entry in entries] == [
        "message.created",
        "tool.completed",
    ]
    assert entries[0]["session_id"] == session_id
    assert entries[0]["turn_id"] == "turn_test"
    assert entries[0]["actor"] == "user"
    assert entries[0]["payload"] == {"content": "hello"}
    assert entries[1]["payload"]["score"] == "nan"
    assert all(set(entry) == {
        "timestamp",
        "event",
        "session_id",
        "turn_id",
        "actor",
        "payload",
    } for entry in entries)


def test_writer_implements_transcript_sink_contract() -> None:
    writer = TranscriptWriter("", session_id="session_test")

    assert isinstance(writer, TranscriptSink)


def test_reader_returns_written_entries(tmp_path) -> None:
    session_id = new_sid(new_cid())
    store = ConversationTranscriptStore(tmp_path / "sessions")
    path = store.path_for_session(session_id)
    writer = store.writer(
        path,
        session_id=session_id,
        turn_id="turn_test",
    )

    writer.open()
    writer.append(
        "message.created",
        actor="assistant",
        payload={"content": "done"},
    )
    writer.close()

    entries = store.reader(path).read()

    assert len(entries) == 1
    assert entries[0].event == "message.created"
    assert entries[0].session_id == session_id
    assert entries[0].turn_id == "turn_test"
    assert entries[0].actor == "assistant"
    assert entries[0].payload == {"content": "done"}


def test_reader_tail_returns_only_latest_events(tmp_path) -> None:
    session_id = new_sid(new_cid())
    path = tmp_path / "session.jsonl"
    writer = TranscriptWriter(
        path,
        session_id=session_id,
        turn_id="turn_test",
    )
    writer.open()
    for index in range(80):
        writer.append(
            "message.created",
            actor="assistant",
            payload={"content": f"事件 {index} " + "x" * 180},
        )
    writer.close()

    entries = TranscriptReader(path).read_tail(3)

    assert [entry.payload["content"].split()[1] for entry in entries] == [
        "77",
        "78",
        "79",
    ]


def test_reader_skips_damaged_and_invalid_lines(tmp_path) -> None:
    path = tmp_path / "session.jsonl"
    valid = {
        "timestamp": "2026-08-02T00:00:00.000Z",
        "event": "future.event",
        "session_id": "session_test",
        "turn_id": None,
        "actor": "system",
        "payload": {"value": 1},
    }
    invalid = {**valid, "payload": "invalid"}
    path.write_text(
        "\n".join([
            "{\"event\":",
            json.dumps(invalid),
            json.dumps(valid),
        ]),
        encoding="utf-8",
    )

    assert ConversationTranscriptStore.reader(path).read() == (
        TranscriptEntry.from_dict(valid),
    )


def test_replay_merges_message_updates_and_tool_outcomes() -> None:
    def entry(
        event: str,
        *,
        actor: str,
        payload: dict,
    ) -> TranscriptEntry:
        return TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event=event,
            session_id="session_test",
            turn_id="turn_test",
            actor=actor,
            payload=payload,
        )

    replay = TranscriptReplay((
        entry(
            "message.created",
            actor="user",
            payload={"content": "original"},
        ),
        entry(
            "message.updated",
            actor="user",
            payload={"content": "canonical"},
        ),
        entry(
            "tool.started",
            actor="tool",
            payload={
                "call_id": "call_1",
                "name": "shell_command",
                "arguments": {"command": "pwd"},
            },
        ),
        entry(
            "tool.completed",
            actor="tool",
            payload={
                "call_id": "call_1",
                "ok": True,
                "result": {"output": "workspace"},
            },
        ),
        entry("future.event", actor="system", payload={}),
    )).build()

    assert [item.event for item in replay] == [
        "message.created",
        "tool.completed",
    ]
    assert replay[0].payload["content"] == "canonical"
    assert replay[1].payload == {
        "call_id": "call_1",
        "name": "shell_command",
        "arguments": {"command": "pwd"},
        "ok": True,
        "result": {"output": "workspace"},
    }


def test_replay_updates_assistant_item_by_stable_item_id() -> None:
    def entry(event: str, payload: dict) -> TranscriptEntry:
        return TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event=event,
            session_id="session_test",
            turn_id="turn_test",
            actor="assistant",
            payload=payload,
        )

    replay = TranscriptReplay((
        entry("message.created", {
            "content": "partial",
            "item_id": "item-1",
            "presentation_epoch": 1,
            "round": 1,
            "attempt": 1,
        }),
        entry("message.updated", {
            "content": "complete",
            "item_id": "item-1",
        }),
    )).build()

    assert len(replay) == 1
    assert replay[0].payload["content"] == "complete"


def test_replay_merges_cold_attach_duplicate_assistant_item() -> None:
    """确保从零重放同一远端 Item 时只保留最新的完整正文。"""
    def entry(content: str) -> TranscriptEntry:
        return TranscriptEntry(
            timestamp="2026-09-05T00:00:00.000Z",
            event="message.created",
            session_id="session_test",
            turn_id="turn_test",
            actor="assistant",
            payload={
                "content": content,
                "item_id": "item-stable",
                "presentation_epoch": 1,
                "round": 1,
                "attempt": 1,
            },
        )

    replay = TranscriptReplay((
        entry("partial before disconnect"),
        entry("complete after attach replay"),
    )).build()

    assert len(replay) == 1
    assert replay[0].payload["content"] == "complete after attach replay"


def test_replay_supersedes_only_named_assistant_item() -> None:
    def entry(event: str, payload: dict) -> TranscriptEntry:
        return TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event=event,
            session_id="session_test",
            turn_id="turn_test",
            actor="assistant",
            payload=payload,
        )

    replay = TranscriptReplay((
        entry("message.created", {
            "content": "old one",
            "item_id": "item-1",
            "presentation_epoch": 1,
            "round": 1,
            "attempt": 1,
        }),
        entry("message.created", {
            "content": "old two",
            "item_id": "item-2",
            "presentation_epoch": 1,
            "round": 1,
            "attempt": 1,
        }),
        entry("message.superseded", {
            "scope": "response",
            "supersedes_item_id": "item-1",
            "presentation_epoch": 1,
            "round": 1,
            "attempt": 2,
        }),
    )).build()

    assert [item.payload["item_id"] for item in replay] == ["item-2"]


def test_replay_merges_javascript_result_with_original_source() -> None:
    def entry(event: str, payload: dict) -> TranscriptEntry:
        return TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event=event,
            session_id="session_test",
            turn_id="turn_test",
            actor="tool",
            payload=payload,
        )

    replay = TranscriptReplay((
        entry(
            "tool.started",
            {
                "call_id": "call_js",
                "name": "cua_repl_js",
                "arguments": {"code": "console.log('ready');"},
            },
        ),
        entry(
            "tool.completed",
            {
                "call_id": "call_js",
                "ok": True,
                "result": {"output": "ready"},
            },
        ),
    )).build()

    assert [item.event for item in replay] == ["tool.completed"]
    assert replay[0].payload["name"] == "cua_repl_js"
    assert replay[0].payload["arguments"] == {"code": "console.log('ready');"}
    assert replay[0].payload["result"] == {"output": "ready"}


def test_replay_retracted_assistant_does_not_move_javascript_result_to_the_wrong_call() -> None:
    def event(kind: str, actor: TranscriptActor, **payload) -> TranscriptEntry:
        return TranscriptEntry("2026-08-02T00:00:00Z", kind, "sid", "turn", actor, payload)

    arguments = {"title": "读取数据", "code": "await read()"}
    replay = TranscriptReplay((
        event("message.created", "assistant", item_id="draft", content="草稿"),
        event("tool.started", "tool", call_id="a", name="cua_repl_js", arguments=arguments),
        event("message.superseded", "assistant", supersedes_item_id="draft"),
        event("tool.started", "tool", call_id="b", name="cua_repl_js", arguments={"code": "calculate()"}),
        event("tool.failed", "tool", call_id="b", ok=False, result={"error": "unavailable"}),
        event("tool.completed", "tool", call_id="a", ok=True, result={"output": "ok"}),
    )).build()

    assert [(item.event, item.payload["call_id"]) for item in replay] == [
        ("tool.completed", "a"), ("tool.failed", "b"),
    ]
    assert replay[0].payload["arguments"] == arguments
    assert replay[1].payload["arguments"] == {"code": "calculate()"}


def test_replay_duplicate_javascript_facts_do_not_reopen_a_completed_call() -> None:
    def event(turn: str, kind: str, **payload) -> TranscriptEntry:
        return TranscriptEntry("2026-08-02T00:00:00Z", kind, "sid", turn, "tool", {"call_id": "js", **payload})

    first = event("one", "tool.started", name="cua_repl_js", arguments={"title": "标题", "code": "read()"})
    result = event("one", "tool.completed", arguments={}, ok=True, result={"output": "done"})
    next_turn = event("two", "tool.started", name="cua_repl_js", arguments={"code": "write()"})
    replay = TranscriptReplay((first, first, result, result, first, next_turn)).build()

    assert len(replay) == 2
    assert replay[0].event == "tool.completed"
    assert replay[0].payload["arguments"] == first.payload["arguments"]
    assert replay[1] == next_turn


def test_replay_supersedes_only_the_retried_model_response() -> None:
    """验证 provider retry 保留同一展示代次中的前序模型 round。"""
    def entry(event: str, payload: dict) -> TranscriptEntry:
        return TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event=event,
            session_id="session_test",
            turn_id="turn_test",
            actor="assistant",
            payload=payload,
        )

    replay = TranscriptReplay((
        entry("message.created", {
            "content": "round one",
            "presentation_epoch": 1,
            "round": 1,
            "attempt": 1,
        }),
        entry("message.created", {
            "content": "round two partial",
            "presentation_epoch": 1,
            "round": 2,
            "attempt": 1,
        }),
        entry("message.superseded", {
            "scope": "response",
            "presentation_epoch": 1,
            "round": 2,
            "attempt": 2,
        }),
        entry("message.created", {
            "content": "round two final",
            "presentation_epoch": 1,
            "round": 2,
            "attempt": 2,
        }),
    )).build()

    assert [item.payload["content"] for item in replay] == [
        "round one",
        "round two final",
    ]


def test_replay_presentation_takeover_supersedes_the_entire_old_epoch() -> None:
    """验证 Worker 接管仍会排除整个旧展示代次。"""
    def entry(event: str, payload: dict) -> TranscriptEntry:
        return TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event=event,
            session_id="session_test",
            turn_id="turn_test",
            actor="assistant",
            payload=payload,
        )

    replay = TranscriptReplay((
        entry("message.created", {
            "content": "old round one",
            "presentation_epoch": 1,
            "round": 1,
            "attempt": 1,
        }),
        entry("message.created", {
            "content": "old round two",
            "presentation_epoch": 1,
            "round": 2,
            "attempt": 1,
        }),
        entry("message.superseded", {
            "scope": "presentation",
            "presentation_epoch": 1,
            "superseded_by_epoch": 2,
        }),
        entry("message.created", {
            "content": "recovered",
            "presentation_epoch": 2,
            "round": 2,
            "attempt": 1,
        }),
    )).build()

    assert [item.payload["content"] for item in replay] == ["recovered"]


def test_store_finds_only_existing_transcript_path(tmp_path) -> None:
    session_id = new_sid(new_cid())
    store = ConversationTranscriptStore(tmp_path / "sessions")

    assert store.existing_path_for_session(session_id) == ""

    path = store.path_for_session(session_id)

    assert store.existing_path_for_session(session_id) == path


def test_replay_deduplicates_context_compaction_by_item_and_event_seq() -> None:
    """验证断线重放不会为同一压缩 Item 创建重复历史标记。"""
    def entry(event_seq: int, replacement_version: int) -> TranscriptEntry:
        return TranscriptEntry(
            timestamp="2026-09-08T00:00:00.000Z",
            event="context.compacted",
            session_id="session_test",
            turn_id="turn_test",
            actor="system",
            payload={
                "item_id": "compaction_test",
                "event_seq": event_seq,
                "replacement_version": replacement_version,
            },
        )

    replay = TranscriptReplay((
        entry(3, 1),
        entry(3, 1),
        entry(4, 2),
    )).build()

    assert len(replay) == 1
    assert replay[0].payload["event_seq"] == 4
    assert replay[0].payload["replacement_version"] == 2
