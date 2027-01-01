# -*- coding: utf-8 -*-

from types import SimpleNamespace

import pytest
from prompt_toolkit.utils import get_cwidth

from agent.domain.transcripts import (
    TranscriptEntry,
    TranscriptReplay,
)
from frontends.tui.core.document import TuiDocument
from frontends.tui.core.render import fragments_text
from frontends.tui.features import history
from frontends.tui.core.hyperlinks import terminal_hyperlink_from_style
from frontends.tui.contracts.resume import (
    ResumeDensity,
    ResumeFilterMode,
    ResumePreviewStatus,
    ResumeRow,
    ResumeSessionStatus,
    ResumeSortKey,
)


def _history_host(reader) -> SimpleNamespace:
    """构造只暴露正式会话历史端口的测试宿主。"""
    return SimpleNamespace(
        conversation=SimpleNamespace(
            history=SimpleNamespace(read_transcript=reader),
        ),
    )


def test_history_restores_kernel_plan_and_step_states():
    entries = [
        TranscriptEntry("t", "plan.updated", "s", "turn", "assistant", payload)
        for payload in (
            {"explanation": "proposed steps", "plan": []},
            {"explanation": "", "plan": [{"step": "inspect", "status": "completed"}]},
        )
    ]
    blocks = history._render_replay_blocks(TranscriptReplay(entries).build(), terminal_width=80)
    assert [block.kind for block in blocks] == ["plan", "plan"]
    assert "proposed steps" in fragments_text(blocks[0].display_block.fragments)
    assert "✔ inspect" in fragments_text(blocks[1].display_renderer(40).fragments)


@pytest.mark.parametrize("action,data,ok,label", [
    ("observe", {}, True, "Inspected window"),
    ("observe", {"image": {}}, True, "Captured screenshot"),
    ("set_value", {"effect": "unverifiable"}, True, "Text replacement unconfirmed"),
    ("set_value", {"effect": "mismatch"}, True, "Text differs from requested value"),
    ("set_value", {"effect": "confirmed"}, True, "Verified text replacement"),
    ("click", {"error": "stale_observation"}, False, "Failed: Clicking · stale_observation"),
])
def test_desktop_history_keeps_evidence_and_reflows_without_exposing_input(action, data, ok, label):
    entry = TranscriptEntry(
        timestamp="t", event="tool.completed" if ok else "tool.failed", session_id="s", turn_id="t", actor="tool",
        payload={"call_id": "old", "name": "computer", "arguments": {"action": action, "text": "PRIVATE INPUT"},
                 "ok": ok, "result": {"ok": ok, "text": "FULL DETAIL", "data": data, "attachments": []}},
    )
    block, = history._render_replay_blocks((entry,), terminal_width=80)
    summary = fragments_text(block.display_block.fragments)
    assert label in summary
    assert "PRIVATE INPUT" not in summary and "FULL DETAIL" not in summary
    assert "FULL DETAIL" in block.raw_text and "PRIVATE INPUT" in block.raw_text
    for width in (1, 12, 32):
        lines = fragments_text(block.display_renderer(width).fragments).splitlines()
        assert all(get_cwidth(line) <= width for line in lines)


def test_computer_history_groups_adjacent_calls_without_losing_payloads():
    entries = []
    for call_id, action in (("one", "observe"), ("two", "click")):
        for event in ("tool.started", "tool.completed"):
            entries.append(TranscriptEntry(
                timestamp="2026-11-06T00:00:00Z", event=event, session_id="sid", turn_id="turn", actor="tool",
                payload={"call_id": call_id, "name": "computer", "arguments": {"action": action},
                         "ok": True, "result": {"ok": True, "text": "FULL RESULT", "data": {"private": "DETAIL"}, "attachments": []}},
            ))
    entries.append(TranscriptEntry(
        timestamp="2026-11-06T00:00:01Z", event="tool.started", session_id="sid", turn_id="next", actor="tool",
        payload={"call_id": "three", "name": "computer", "arguments": {"action": "type_text"}},
    ))
    entries.append(TranscriptEntry(
        timestamp="2026-11-06T00:00:02Z", event="turn.interrupted", session_id="sid", turn_id="next", actor="system",
    ))
    blocks = history._render_replay_blocks(TranscriptReplay(entries).build(), terminal_width=80)
    assert "Used computer · 2 actions" in fragments_text(blocks[0].display_block.fragments)
    assert "DETAIL" not in fragments_text(blocks[0].display_block.fragments)
    assert "DETAIL" in fragments_text(blocks[0].transcript_block.fragments)
    assert "Used computer · 1 action · 1 interrupted" in fragments_text(blocks[1].display_block.fragments)
    assert len(blocks) == 3
    assert all("Using computer" not in fragments_text(block.display_block.fragments) for block in blocks)


@pytest.mark.anyio
async def test_history_session_builds_resume_request_and_maps_row() -> None:
    record = {
        "cid": "cid_test_12345678",
        "sid": "sid_test_1_abcdef",
        "title": "explain the current architecture",
        "workspace": r"D:\Projects\SampleApp",
        "source": "tui",
        "branch": "feature/resume",
        "status": "archived",
        "created_at": 1,
        "updated_at": 1,
    }
    requests = []

    class Runtime(object):
        async def view_resume_picker(self, request):
            requests.append(request)
            return request.rows[0]

    selected = await history.choose_history_session(
        Runtime(),
        [record],
        filter_workspace=r"D:\Projects\SampleApp",
    )

    assert selected is record
    request = requests[0]
    assert request.rows[0].cid == record["cid"]
    assert request.rows[0].sid == record["sid"]
    assert request.rows[0].title == record["title"]
    assert request.rows[0].workspace == "d:/Projects/SampleApp"
    assert request.rows[0].source == "tui"
    assert request.rows[0].created_at_ms == 1
    assert request.rows[0].updated_at_ms == 1
    assert request.rows[0].branch == "feature/resume"
    assert request.rows[0].status is ResumeSessionStatus.ARCHIVED
    assert request.filter_workspace == "d:/Projects/SampleApp"
    assert request.initial_filter is ResumeFilterMode.CWD
    assert request.initial_sort is ResumeSortKey.UPDATED
    assert request.initial_density is ResumeDensity.DENSE


@pytest.mark.anyio
async def test_history_session_empty_and_invalid_records_still_open_picker() -> None:
    record = {
        "cid": "invalid",
        "sid": "invalid",
    }
    requests = []

    class Runtime(object):
        async def view_resume_picker(self, request):
            requests.append(request)
            return None

    selected = await history.choose_history_session(
        Runtime(),
        [record],
        show_workspace=True,
    )

    assert selected is None
    assert requests[0].rows == ()
    assert requests[0].show_workspace
    assert requests[0].initial_filter is ResumeFilterMode.ALL


@pytest.mark.anyio
async def test_history_all_workspaces_starts_with_all_filter() -> None:
    requests = []

    class Runtime:
        async def view_resume_picker(self, request):
            requests.append(request)
            return None

    await history.choose_history_session(
        Runtime(), [], filter_workspace=r"D:\Projects\SampleApp", show_workspace=True,
    )
    assert requests[0].initial_filter is ResumeFilterMode.ALL
    assert requests[0].filter_workspace is not None


@pytest.mark.anyio
async def test_history_resume_preview_loader_returns_recent_conversation() -> None:
    row = ResumeRow(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
        title="continue",
        workspace="D:/workspace",
        source="tui",
        created_at_ms=1,
        updated_at_ms=2,
    )
    entries = tuple(
        TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event="message.created",
            session_id=row.sid,
            turn_id=f"turn_{index}",
            actor=actor,
            payload={"content": text},
        )
        for index, (actor, text) in enumerate((
            ("user", "recent user"),
            ("assistant", "recent assistant"),
        ))
    )

    controller = _history_host(lambda _session_id: entries)
    preview = await history.HistoryResumePreviewLoader(controller).load(
        row,
        width=40,
    )

    assert preview.row_key == row.key
    assert preview.status is ResumePreviewStatus.READY
    assert preview.blocks == (
        (("class:resume-picker.preview.user", "recent user"),),
        (("class:resume-picker.preview.assistant", "recent assistant"),),
    )


@pytest.mark.anyio
async def test_history_resume_transcript_loader_preserves_full_rendered_blocks() -> None:
    row = ResumeRow(
        cid="cid_test_12345678",
        sid="sid_test_1_abcdef",
        title="continue",
        workspace="D:/workspace",
        source="tui",
        created_at_ms=1,
        updated_at_ms=2,
    )
    entries = tuple(
        TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event="message.created",
            session_id=row.sid,
            turn_id=f"turn_{index}",
            actor=actor,
            payload={"content": text},
        )
        for index, (actor, text) in enumerate((
            ("user", "recent user"),
            ("assistant", "recent assistant"),
        ))
    )

    transcript = await history.HistoryResumeTranscriptLoader(
        _history_host(lambda _session_id: entries)
    ).load(row, width=40)

    assert transcript.row_key == row.key
    assert transcript.status is ResumePreviewStatus.READY
    assert len(transcript.blocks) == 2
    assert "recent user" in history.sanitize_terminal_text(
        "".join(value for _style, value in transcript.blocks[0])
    )


def test_history_transcript_replays_messages_and_tool_result() -> None:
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

    entries = (
        entry(
            "message.created",
            actor="user",
            payload={
                "content": "show the workspace",
                "attachments": [{"filename": "screen.png"}],
                "extras": {"selection": "src/app.py"},
            },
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
                "duration_ms": 120,
                "result": {
                    "ok": True,
                    "text": "D:/workspace",
                    "attachments": [],
                    "data": {"output": "D:/workspace"},
                },
            },
        ),
        entry(
            "message.created",
            actor="assistant",
            payload={"content": "**Done**"},
        ),
        entry(
            "context.compacted",
            actor="system",
            payload={"summary": "Context compacted · 20 -> 4 items"},
        ),
    )

    def read_transcript(session_id):
        assert session_id == "session_test"
        return entries

    blocks = history.load_history_transcript(
        _history_host(read_transcript),
        "session_test",
        terminal_width=60,
    )

    assert [block.kind for block in blocks] == [
        "user",
        "operation",
        "assistant",
        "notice",
    ]
    assert blocks[0].turn_id == "turn_test"
    assert blocks[0].prompt == "show the workspace"
    assert blocks[0].attachments == ({"filename": "screen.png"},)
    assert blocks[0].extras == {"selection": "src/app.py"}
    assert blocks[0].source is entries[0]
    assert blocks[0].raw_text == "show the workspace"
    assert isinstance(blocks[1].source, TranscriptEntry)
    assert blocks[1].source.event == "tool.completed"
    assert blocks[1].raw_text == "pwd\nD:/workspace"
    assert blocks[2].source is entries[3]
    assert blocks[2].raw_text == "**Done**"
    assert blocks[3].source is entries[4]
    assert blocks[3].raw_text == "• Context compacted"
    assert "pwd" in "".join(
        text for _style, text in blocks[1].transcript_block.fragments
    )
    assert "D:/workspace" in "".join(
        text for _style, text in blocks[1].transcript_block.fragments
    )
    assert "(no output)" not in "".join(
        text for _style, text in blocks[1].transcript_block.fragments
    )
    assert "✓ • 120ms" in "".join(
        text for _style, text in blocks[1].transcript_block.fragments
    )
    assert "".join(
        text for _style, text in blocks[1].transcript_block.fragments
    ).splitlines()[-1] == "✓ • 120ms"
    assert "Done" in "".join(
        text for _style, text in blocks[2].display_block.fragments
    )
    assert "• Context compacted" == "".join(
        text for _style, text in blocks[3].display_block.fragments
    )


def test_history_transcript_merges_patch_lifecycle_into_one_cell() -> None:
    raw_patch = (
        "*** Begin Patch\n"
        "*** Update File: sample.py\n"
        "@@\n"
        "-old\n"
        "+new\n"
        "*** End Patch"
    )
    preview = {
        "files": [{
            "path": "sample.py",
            "source_path": None,
            "action": "modify",
        }],
        "delta": {
            "exact": True,
            "changes": [{
                "path": "sample.py",
                "source_path": None,
                "action": "modify",
                "old_content": "old\n",
                "new_content": "new\n",
                "hunks": [{"lines": [
                    {"kind": "remove", "text": "old", "old_line": 1, "new_line": None},
                    {"kind": "add", "text": "new", "old_line": None, "new_line": 1},
                ]}],
            }],
        },
    }

    def entry(event: str, payload: dict) -> TranscriptEntry:
        return TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event=event,
            session_id="session_patch",
            turn_id="turn_patch",
            actor="tool",
            payload=payload,
        )

    entries = (
        entry("tool.started", {
            "call_id": "call_patch",
            "name": "apply_patch",
            "arguments": {"patch": raw_patch},
            "patch_preview": preview,
        }),
        entry("tool.completed", {
            "call_id": "call_patch",
            "name": "apply_patch",
            "ok": True,
            "duration_ms": 14,
            "result": {
                "ok": True,
                "text": "",
                "attachments": [],
                "data": {
                    "files": [{
                        "path": "sample.py",
                        "source_path": None,
                        "action": "modify",
                        "added_lines": 1,
                        "removed_lines": 1,
                    }],
                    "delta": {
                        "exact": True,
                        "changes": [{
                            "path": "sample.py",
                            "source_path": None,
                            "action": "modify",
                            "old_content": "old\n",
                            "new_content": "new\n",
                            "hunks": [{"lines": [
                                {"kind": "remove", "text": "old", "old_line": 1, "new_line": None},
                                {"kind": "add", "text": "new", "old_line": None, "new_line": 1},
                            ]}],
                        }],
                    },
                },
            },
        }),
    )

    def read_transcript(session_id):
        assert session_id == "session_patch"
        return entries

    blocks = history.load_history_transcript(
        _history_host(read_transcript),
        "session_patch",
        terminal_width=60,
    )
    display = "".join(
        text for _style, text in blocks[0].display_block.fragments
    )

    assert len(blocks) == 1
    assert blocks[0].source.event == "tool.completed"
    assert blocks[0].raw_text == raw_patch
    assert display == (
        "• Edited sample.py (+1 -1)\n"
        "    1 -old\n"
        "    1 +new"
    )
    assert "Applying patch" not in display


def test_declined_command_history_does_not_report_a_process_failure() -> None:
    entry = TranscriptEntry("t", "tool.failed", "sid", "turn", "tool", {
        "name": "exec_command", "status": "declined", "call_id": "c",
        "arguments": {"command": "echo test"},
        "result": {"ok": False, "text": "", "data": {"exit_code": None}, "attachments": []},
    })
    block, = history._render_replay_blocks((entry,), terminal_width=80)
    for text in (fragments_text(block.display_block.fragments), fragments_text(block.transcript_block.fragments), block.raw_text):
        assert "Command declined" in text and "echo test" in text
        assert "Failed" not in text and "stderr empty" not in text


def test_history_patch_failure_reads_current_result_envelope() -> None:
    entry = TranscriptEntry(
        timestamp="2026-08-02T00:00:00.000Z",
        event="tool.failed",
        session_id="session_patch",
        turn_id="turn_patch",
        actor="tool",
        payload={
            "call_id": "call_patch",
            "name": "apply_patch",
            "arguments": {"patch": "*** Begin Patch\n*** End Patch"},
            "ok": False,
            "result": {
                "ok": False,
                "text": "patch context mismatch",
                "attachments": [],
                "data": {"reason": "patch_context_mismatch"},
            },
        },
    )

    blocks = history._render_replay_blocks((entry,), terminal_width=60)
    display = "".join(
        text for _style, text in blocks[0].display_block.fragments
    )

    assert display == (
        "✘ Failed to apply patch\n"
        "  reason: patch_context_mismatch"
    )


def test_history_drops_patch_start_without_new_protocol_preview() -> None:
    entry = TranscriptEntry(
        timestamp="2026-08-02T00:00:00.000Z",
        event="tool.started",
        session_id="session_patch",
        turn_id="turn_patch",
        actor="tool",
        payload={
            "call_id": "call_patch",
            "name": "apply_patch",
            "arguments": {"patch": "patch"},
        },
    )

    assert TranscriptReplay((entry,)).build() == ()


def test_history_patch_failure_without_result_uses_recorded_exception() -> None:
    entry = TranscriptEntry(
        timestamp="2026-08-02T00:00:00.000Z",
        event="tool.failed",
        session_id="session_patch",
        turn_id="turn_patch",
        actor="tool",
        payload={
            "call_id": "call_patch",
            "name": "apply_patch",
            "arguments": {"patch": "*** Begin Patch\n*** End Patch"},
            "ok": False,
            "error": "OSError: disk full",
        },
    )

    blocks = history._render_replay_blocks((entry,), terminal_width=60)
    display = "".join(
        text for _style, text in blocks[0].display_block.fragments
    )

    assert display == (
        "✘ Failed to apply patch\n"
        "  error: OSError: disk full"
    )


def test_history_patch_failure_keeps_persisted_preview_cell() -> None:
    preview = {
        "files": [{
            "path": "sample.py",
            "source_path": None,
            "action": "modify",
        }],
        "delta": {
            "exact": True,
            "changes": [{
                "path": "sample.py",
                "action": "modify",
                "old_content": "old\n",
                "new_content": "new\n",
                "hunks": [{"lines": [
                    {"kind": "remove", "text": "old", "old_line": 1, "new_line": None},
                    {"kind": "add", "text": "new", "old_line": None, "new_line": 1},
                ]}],
                "source_path": None,
            }],
        },
    }
    entries = (
        TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event="tool.started",
            session_id="session_patch",
            turn_id="turn_patch",
            actor="tool",
            payload={
                "call_id": "call_patch",
                "name": "apply_patch",
                "arguments": {"patch": "patch"},
                "patch_preview": preview,
            },
        ),
        TranscriptEntry(
            timestamp="2026-08-02T00:00:00.001Z",
            event="tool.failed",
            session_id="session_patch",
            turn_id="turn_patch",
            actor="tool",
            payload={
                "call_id": "call_patch",
                "name": "apply_patch",
                "arguments": {"patch": "patch"},
                "ok": False,
                "result": {
                    "ok": False,
                    "text": "patch context mismatch",
                    "attachments": [],
                    "data": {"reason": "patch_context_mismatch"},
                },
            },
        ),
    )

    replay = TranscriptReplay(entries).build()
    blocks = history._render_replay_blocks(replay, terminal_width=80)
    displays = tuple(
        "".join(text for _style, text in block.display_block.fragments)
        for block in blocks
    )

    assert displays == (
        "• Edited sample.py (+1 -1)\n"
        "    1 -old\n"
        "    1 +new",
        "✘ Failed to apply patch\n"
        "  reason: patch_context_mismatch",
    )


def test_history_tool_result_rejects_unwrapped_payload() -> None:
    with pytest.raises(TypeError, match="result ok must be a boolean"):
        history._transcript_tool_result(
            {"reason": "patch_context_mismatch"},
            expected_ok=False,
            error=None,
        )


@pytest.mark.parametrize(
    "title, data, repeat_code",
    [
        ("", {"output": "done"}, False),
        ("", {}, False),
        ("检查页面", {}, True),
        ("读取结果", {"output": "done"}, True),
    ],
)
def test_history_transcript_combines_javascript_source_and_result_in_one_block(
    title: str, data: dict[str, str], repeat_code: bool,
) -> None:
    source = "const value = 1;"
    arguments = {"code": source}
    if title:
        arguments["title"] = title
    entries = (
        TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event="tool.started",
            session_id="session_test",
            turn_id="turn_test",
            actor="tool",
            payload={
                "call_id": "call_js",
                "name": "cua_repl_js",
                "arguments": arguments,
            },
        ),
        TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event="tool.completed",
            session_id="session_test",
            turn_id="turn_test",
            actor="tool",
            payload={
                "call_id": "call_js",
                **({"arguments": {"code": source}} if repeat_code else {}),
                "ok": True,
                "result": {
                    "ok": True,
                    "text": "done",
                    "attachments": [],
                    "data": data,
                },
            },
        ),
    )

    blocks = history.load_history_transcript(
        _history_host(lambda _session_id: entries),
        "session_test",
        terminal_width=80,
    )

    block, = blocks
    assert block.kind == "operation"
    assert block.raw_text == "done"
    header = f"• {title or 'cua_repl.js'} · Completed"
    assert fragments_text(block.display_block.fragments) == f"{header}\n  └ done"
    assert fragments_text(block.transcript_block.fragments) == f"{header}\n{source}\n\ndone"


def test_history_generic_tool_reads_current_result_envelope_text() -> None:
    entry = TranscriptEntry(
        timestamp="2026-09-05T00:00:00.000Z",
        event="tool.completed",
        session_id="session_generic",
        turn_id="turn_generic",
        actor="tool",
        payload={
            "call_id": "call_generic",
            "name": "external_lookup",
            "arguments": {"query": "current contract"},
            "ok": True,
            "result": {
                "ok": True,
                "text": "lookup complete",
                "attachments": [],
                "data": {"items": [{"title": "result"}]},
            },
        },
    )

    blocks = history._render_replay_blocks((entry,), terminal_width=80)
    display = "".join(
        text for _style, text in blocks[0].display_block.fragments
    )

    assert "lookup complete" in display
    assert '"attachments"' not in display
    assert '"data"' not in display


def test_history_transcript_falls_back_to_legacy_cursor_title() -> None:
    blocks = history.load_history_transcript(
        _history_host(lambda _session_id: ()),
        "session_legacy",
        terminal_width=60,
        record={"title": "legacy question"},
    )

    assert len(blocks) == 1
    assert blocks[0].kind == "user"
    assert blocks[0].prompt == "legacy question"
    assert blocks[0].raw_text == "legacy question"


def test_history_transcript_uses_placeholder_when_content_is_unavailable() -> None:
    blocks = history.load_history_transcript(
        _history_host(lambda _session_id: ()),
        "session_missing",
        terminal_width=60,
    )

    assert len(blocks) == 1
    assert blocks[0].kind == "notice"
    assert blocks[0].raw_text == (
        "Earlier transcript content is unavailable (session_missing)."
    )


@pytest.mark.parametrize(
    ("event", "payload", "expected"),
    [
        ("turn.failed", {"error": "request failed"}, "■ request failed"),
        (
            "turn.incomplete",
            {"error": "max_output_tokens"},
            "■ max_output_tokens",
        ),
        ("turn.interrupted", {}, "Turn interrupted"),
    ],
)
def test_history_transcript_marks_terminal_notices(event, payload, expected) -> None:
    entry = TranscriptEntry(
        timestamp="2026-08-02T00:00:00.000Z",
        event=event,
        session_id="session_notice",
        turn_id="turn_notice",
        actor="system",
        payload=payload,
    )

    blocks = history.load_history_transcript(
        _history_host(lambda _session_id: (entry,)),
        "session_notice",
        terminal_width=60,
    )

    assert "".join(
        text for _style, text in blocks[0].display_block.fragments
    ) == expected


def test_history_transcript_restores_markdown_hyperlink_metadata() -> None:
    entry = TranscriptEntry(
        timestamp="2026-08-02T00:00:00.000Z",
        event="message.created",
        session_id="session_link",
        turn_id="turn_link",
        actor="assistant",
        payload={"content": "[docs](https://example.com/docs)"},
    )

    linked = history.load_history_transcript(
        _history_host(lambda _session_id: (entry,)),
        "session_link",
        terminal_width=60,
        hyperlinks=True,
    )
    plain = history.load_history_transcript(
        _history_host(lambda _session_id: (entry,)),
        "session_link",
        terminal_width=60,
        hyperlinks=False,
    )

    assert linked[0].raw_text == "[docs](https://example.com/docs)"
    assert any(
        terminal_hyperlink_from_style(style) == "https://example.com/docs"
        for style, _text in linked[0].transcript_block.fragments
    )
    assert all(
        style != "[ZeroWidthEscape]"
        for style, _text in plain[0].transcript_block.fragments
    )


def test_history_transcript_restores_responsive_markdown_tables() -> None:
    source = (
        "| Name | Status | Description |\n"
        "|---|---|---|\n"
        "| API | Ready | Service is available |"
    )
    entry = TranscriptEntry(
        timestamp="2026-08-02T00:00:00.000Z",
        event="message.created",
        session_id="session_table",
        turn_id="turn_table",
        actor="assistant",
        payload={"content": source},
    )

    cell = history.load_history_transcript(
        _history_host(lambda _session_id: (entry,)),
        "session_table",
        terminal_width=24,
    )[0]
    narrow = "".join(text for _style, text in cell.display_block.fragments)

    assert cell.source_renderer is not None
    assert cell.source_render_width == 24
    assert "  Description" in narrow
    assert all(get_cwidth(line) <= 24 for line in narrow.splitlines())

    wide = cell.source_renderer(source, 60)
    wide_text = "".join(text for _style, text in wide.fragments)

    assert "━" in wide_text
    assert "Name  Status" in wide_text


def test_computer_history_uses_own_turn_interruption_across_intervening_body() -> None:
    entries = tuple(TranscriptEntry(
        timestamp="2026-11-06T00:00:00Z", event=event, session_id="sid", turn_id=turn_id,
        actor="tool" if event == "tool.started" else "assistant", payload=payload,
    ) for event, turn_id, payload in (
        ("tool.started", "first", {"call_id": "one", "name": "computer", "arguments": {"action": "observe"}}),
        ("message.created", "first", {"content": "Interleaved body"}),
        ("turn.interrupted", "first", {}),
        ("tool.started", "second", {"call_id": "two", "name": "computer", "arguments": {"action": "observe"}}),
        ("turn.interrupted", "third", {}),
    ))
    blocks = history._render_replay_blocks(entries, terminal_width=100)
    computers = [fragments_text(block.display_block.fragments) for block in blocks if block.kind == "operation"]
    assert "1 interrupted" in computers[0]
    assert "1 unconfirmed" in computers[1]


def test_history_shell_display_reflows_without_changing_transcript() -> None:
    command = "python3 -c \"print('" + "界" * 80 + "')\""
    output_lines = [
        f"output {index} " + "👩\u200d💻" * 30
        for index in range(8)
    ]

    def entry(event: str, payload: dict) -> TranscriptEntry:
        return TranscriptEntry(
            timestamp="2026-08-02T00:00:00.000Z",
            event=event,
            session_id="session_shell_resize",
            turn_id="turn_shell_resize",
            actor="tool",
            payload=payload,
        )

    entries = (
        entry("tool.started", {
            "call_id": "call_shell_resize",
            "name": "shell_command",
            "arguments": {"command": command},
        }),
        entry("tool.completed", {
            "call_id": "call_shell_resize",
            "result": {
                "ok": True,
                "text": "\n".join(output_lines),
                "attachments": [],
                "data": {
                    "command": command,
                    "output_lines": output_lines,
                },
            },
        }),
    )

    blocks = history.load_history_transcript(
        _history_host(lambda _session_id: entries),
        "session_shell_resize",
        terminal_width=20,
    )
    document = TuiDocument()
    document.replace_blocks(blocks)

    narrow = fragments_text(document.fragments(width=20))
    transcript = fragments_text(document.transcript_fragments(width=80))
    wide = fragments_text(document.fragments(width=80))

    assert wide != narrow
    assert get_cwidth(narrow.splitlines()[0]) <= 20
    assert get_cwidth(wide.splitlines()[0]) <= 80
    assert get_cwidth(wide.splitlines()[0]) > get_cwidth(
        narrow.splitlines()[0]
    )
    assert "output 0" in narrow
    assert "output 7" in narrow
    assert "output 7" in wide
    assert "output 2" not in narrow
    assert "output 2" not in wide
    assert "… +4 lines" in narrow
    assert "… +4 lines" in wide
    assert fragments_text(document.transcript_fragments(width=80)) == transcript
    assert command in transcript
    assert output_lines[-1] in transcript
