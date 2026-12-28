"""真实终端、本地内核及独立进程的删除恢复验收。"""

import json
import os
import subprocess
import sys
import time
from dataclasses import (
    asdict,
    replace,
)
from tests.fixtures import public_identifiers as published
from pathlib import Path
import pytest

from infrastructure.persistence.transcripts import ConversationTranscriptStore
from agent.protocol.context_usage import SessionTokenUsageRecord
from tests.agent.stores.sessions.deletion_fixture import (
    rows,
    seeded,
    store,
)
from tests.pty import (
    PtyKey,
    TerminalEnvironment,
    TerminalSize,
    spawn_terminal,
)


pytestmark = pytest.mark.pty_acceptance


class DeletionProbe:
    def __init__(self, directory):
        self.directory = directory
        self.mode = "success"

    @property
    def mode(self):
        return (self.directory / "fault").read_text(encoding="utf-8")

    @mode.setter
    def mode(self, value):
        (self.directory / "fault").write_text(value, encoding="utf-8")

    def actions(self, operation):
        path = self.directory / "actions.jsonl"
        if not path.is_file():
            return []
        events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        return [event for event in events if event["operation"] == operation]

    @property
    def deletes(self):
        return self.actions("delete")

    @property
    def recoveries(self):
        return [event["request_id"] for event in self.actions("recover")]


@pytest.fixture
def deletion_case(tmp_path):
    plan, control = seeded(tmp_path)
    backend = store(tmp_path, plan.root)
    usage = backend.history.load_context_usage(plan.root.cid, plan.root.sid)
    backend.history.save_context_usage(replace(usage, event_seq=2,
        total_token_usage=SessionTokenUsageRecord(17_677, 17_663, 14_976, 0, 14, 0, 1, 0)))
    (tmp_path / "fixture.json").write_text(json.dumps({
        "request_id": plan.request_id,
        "targets": [{"cid": target.cid, "sid": target.sid} for target in plan.targets],
        "control": {"cid": control.cid, "sid": control.sid}, "before": rows(tmp_path),
    }), encoding="utf-8")
    (tmp_path / "config.toml").write_text("shared_configuration = true\n", encoding="utf-8")
    return tmp_path, plan, DeletionProbe(tmp_path)


def launch(directory, *, mode="initial", columns=80, rows_count=28, no_color=False):
    return spawn_terminal(
        [sys.executable, "-m", "tests.pty.session_delete_scenario", str(directory), mode],
        cwd=Path.cwd(), env={**os.environ, "PYTHONUTF8": "1"},
        size=TerminalSize(rows=rows_count, columns=columns),
        terminal=TerminalEnvironment(no_color=no_color),
        failure_artifact_directory=directory / "artifacts",
    )


def command(terminal, text):
    terminal.write_user_text(text)
    terminal.send_key(PtyKey.ENTER)


def confirm(terminal):
    command(terminal, "/delete")
    terminal.wait_for_screen_text("No, keep this session")
    terminal.write_user(b"\x1b[B")
    terminal.send_key(PtyKey.ENTER)


def wait_for(predicate):
    deadline = time.monotonic() + 12
    while not predicate():
        if time.monotonic() > deadline:
            raise TimeoutError("deletion acceptance condition not reached")
        time.sleep(0.02)


def verify_new_process(directory):
    result = subprocess.run(
        [sys.executable, "-m", "tests.manual.session_delete_storage", "--child", "verify", "--directory", str(directory)],
        capture_output=True, text=True, encoding="utf-8", timeout=20,
        env={**os.environ, "PYTHONUTF8": "1"},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    (directory / "new-process-verification.json").write_text(result.stdout, encoding="utf-8")


@pytest.mark.parametrize("columns,rows_count,no_color", [(80, 28, False), (44, 22, False), (36, 18, False), (80, 28, True)])
def test_native_delete_menu_cancel_confirm_and_scope(deletion_case, columns, rows_count, no_color):
    directory, plan, probe = deletion_case
    with launch(directory, columns=columns, rows_count=rows_count, no_color=no_color) as terminal:
        terminal.wait_for_screen_text("DELETE ACCEPTANCE READY", timeout=15)
        for index, key in enumerate((PtyKey.ENTER, PtyKey.ESCAPE, PtyKey.CTRL_C)):
            command(terminal, "/delete")
            terminal.wait_for_screen_text("No, keep this session")
            terminal.save_failure_artifacts(directory / f"cancel-{index}")
            terminal.send_key(key)
            command(terminal, f"继续验收{index}")
            terminal.wait_for_screen_text(f"Accepted: 继续验收{index}")
            assert probe.deletes == []
        command(terminal, "/delete")
        screen = terminal.wait_for_screen_text("No, keep this session")
        assert "› 1. No, keep this session" in screen.visible_text
        if columns == 80:
            # 固定 Codex slash_delete_confirmation_popup 快照，避免依赖未跟踪的参考源码目录。
            expected = (Path(__file__).with_name("fixtures") / "delete_confirmation.txt").read_text(encoding="utf-8").strip("\n")
            actual = "\n".join(line.rstrip() for line in screen.visible_lines).strip("\n")
            assert expected in actual
        terminal.save_failure_artifacts(directory / "default")
        title = terminal.screen.visible_cell("Delete this session?", 2)
        assert title.data == "D" and title.bold
        terminal.write_user(b"\x1b[B")
        selected = terminal.wait_for_screen_text("› 2. Yes, delete and exit")
        terminal.save_failure_artifacts(directory / "selected")
        (directory / "selected-screen.json").write_text(json.dumps(asdict(selected)), encoding="utf-8")
        label = terminal.screen.visible_cell("› 2.", 5)
        cancel_label = terminal.screen.visible_cell("1. No, keep", 5)
        assert label.bold and not label.reverse
        assert label.background == cancel_label.background
        if no_color:
            assert label.foreground == "default"
        (directory / "style-facts.json").write_text(json.dumps({
            "selected_label": asdict(label), "cancel_label": asdict(cancel_label), "no_color": no_color,
        }, indent=2), encoding="utf-8")
        if columns == 80 and not no_color:
            terminal.resize(TerminalSize(rows=18, columns=36))
            terminal.write_user(b"\x1b[D")
            def narrow_warning_visible() -> bool:
                lines = terminal.screen.snapshot().visible_lines
                warning = "Cannot be undone. Subagent threads will also be deleted."
                return any(
                    first.strip() + second.strip() == warning
                    for first, second in zip(lines, lines[1:])
                )

            wait_for(narrow_warning_visible)
            terminal.wait_for_screen_text("› 2. Yes, delete and exit")
            terminal.save_failure_artifacts(directory / "resized-narrow")
            terminal.resize(TerminalSize(rows=28, columns=80))
            terminal.write_user(b"\x1b[D")
            wait_for(lambda: "Permanently delete this session now" in terminal.screen.snapshot().visible_text)
            terminal.save_failure_artifacts(directory / "resized-wide")
        terminal.write_user(b"\r\r")
        assert terminal.wait_for_exit(timeout=15) == 0
        assert len(probe.deletes) == 1
        assert len(probe.deletes[0]["targets"]) == len(plan.targets)
        assert published.RESUME not in terminal.diagnostics().screen.visible_text
        output = terminal.session.output_text()
        assert output.count("Token usage:") == 1
        final = terminal.diagnostics().screen
        assert "Token usage:" in final.visible_text
        terminal.save_failure_artifacts(directory / "deleted-exit")
    verify_new_process(directory)


def test_rejection_then_lost_response_recovers_original_request(deletion_case):
    directory, plan, probe = deletion_case
    backend = store(directory, plan.root)
    probe.mode = "reject"
    with launch(directory) as terminal:
        terminal.wait_for_screen_text("DELETE ACCEPTANCE READY", timeout=15)
        confirm(terminal)
        terminal.wait_for_screen_text("The runtime rejected session deletion")
        assert backend.pending() == ()
        command(terminal, "after rejection")
        terminal.wait_for_screen_text("Accepted: after rejection")
        probe.mode = "lost"
        confirm(terminal)
        terminal.wait_for_screen_text("Deletion outcome is unknown.")
        pending = backend.pending()[0]
        command(terminal, "after lost response")
        terminal.wait_for_screen_text("blocked pending deletion recovery")
        terminal.save_failure_artifacts(directory / "unknown")
        command(terminal, f"/delete recover {pending.request_id}")
        assert terminal.wait_for_exit(timeout=15) == 0
    assert len(probe.deletes) == 2
    assert probe.recoveries == [pending.request_id]
    verify_new_process(directory)


@pytest.mark.parametrize("entry", ["/quit", "/q", "quit", "exit", "/exit", "/shutdown", "ctrl_c", "ctrl_d", "/archive"])
def test_native_exit_entries_share_one_summary(deletion_case, entry):
    directory, plan, probe = deletion_case
    with launch(directory) as terminal:
        terminal.wait_for_screen_text("DELETE ACCEPTANCE READY", timeout=15)
        offset = len(terminal.session.output())
        if entry == "ctrl_c":
            terminal.send_key(PtyKey.CTRL_C)
        elif entry == "ctrl_d":
            terminal.send_key(PtyKey.CTRL_D)
        else:
            command(terminal, entry)
            if entry == "/archive":
                terminal.wait_for_screen_text("Yes, archive and exit")
                terminal.write_user(b"\x1b[B")
                terminal.send_key(PtyKey.ENTER)
        assert terminal.wait_for_exit(timeout=15) == (130 if entry == "ctrl_c" else 0)
        terminal.save_failure_artifacts(directory / "exit")
        raw = terminal.session.output()[offset:]
        screen = terminal.screen.snapshot()
        rendered = "\n".join(line.rstrip() for line in (*screen.scrollback_lines, *screen.visible_lines))
        assert "DELETE ACCEPTANCE READY" in rendered
        assert "■ Token usage: total=2,701 input=2,687 (+ 14,976 cached) output=14" in rendered
        assert raw.count(b"Token usage:") == 1
        assert b"\x1b[3J" not in raw and b"\x1b[2J" not in raw
        assert not screen.cursor.hidden
        if entry == "/archive":
            assert f"Session archived: {plan.root.sid}" in rendered
            assert published.RESUME not in rendered
        else:
            assert f"■ To continue this session, run:\n  {published.RESUME} {plan.root.sid}" in rendered
        facts = json.loads((directory / "initial.json").read_text(encoding="utf-8"))
        assert facts["details"]["resources_closed"]
        assert facts["details"].get("service_termination_requested", False) == (entry == "/shutdown")
    assert not probe.deletes


@pytest.mark.parametrize("columns,no_color,resize", [(80, False, False), (44, False, False), (80, True, False), (80, False, True)])
def test_native_exit_layout_preserves_history_and_command_style(deletion_case, columns, no_color, resize):
    directory, plan, probe = deletion_case
    with launch(directory, columns=columns, no_color=no_color) as terminal:
        terminal.wait_for_screen_text("DELETE ACCEPTANCE READY", timeout=15)
        if resize:
            terminal.resize(TerminalSize(rows=28, columns=36))
            terminal.write_user_text("draft")
            terminal.wait_for_screen_text("draft")
            terminal.send_key(PtyKey.CTRL_C)
            terminal.resize(TerminalSize(rows=28, columns=80))
        command(terminal, "/exit")
        assert terminal.wait_for_exit(timeout=15) == 0
        terminal.save_failure_artifacts(directory / "layout")
        screen = terminal.screen.snapshot()
        assert terminal.session.output_text().count("Token usage:") == 1
        assert "DELETE ACCEPTANCE READY" in screen.scrollback_text + screen.visible_text
        row = next(i for i, line in enumerate(screen.visible_lines) if line.startswith(f"  {published.RESUME}"))
        cell = terminal.screen.cell(row, 2)
        assert not cell.bold
        if no_color:
            assert cell.foreground == "default"
        else:
            assert cell.foreground != "default"
        assert not screen.cursor.hidden


@pytest.mark.parametrize("mode", ["empty", "unconfirmed", "close_failure"])
def test_native_exit_uses_actual_lifecycle_outcome(deletion_case, mode):
    directory, _plan, probe = deletion_case
    with launch(directory, mode=mode) as terminal:
        terminal.wait_for_screen_text("DELETE ACCEPTANCE READY", timeout=15)
        command(terminal, "/exit")
        assert terminal.wait_for_exit(timeout=15) == (1 if mode == "close_failure" else 0)
        terminal.save_failure_artifacts(directory / mode)
        raw = terminal.session.output_text()
        if mode == "unconfirmed":
            assert raw.count("Token usage so far:") == 1
            assert "Remote work may still be running." in raw
            assert published.RESUME in raw
        else:
            assert "Token usage" not in raw
            assert published.RESUME not in raw


@pytest.mark.parametrize("mode", ["streaming", "tool", "retry"])
def test_native_active_ctrl_c_prints_usage_only_after_ctrl_d_exit(deletion_case, mode):
    directory, _plan, probe = deletion_case
    with launch(directory, mode=mode) as terminal:
        terminal.wait_for_screen_text(f"PTY TUI READY {mode}", timeout=15)
        facts_path = directory / f"{mode}.json"
        terminal.send_key(PtyKey.CTRL_C)
        wait_for(lambda: json.loads(facts_path.read_text(encoding="utf-8"))["stage"] == "interrupted_once")
        terminal.send_key(PtyKey.CTRL_C)
        wait_for(lambda: json.loads(facts_path.read_text(encoding="utf-8"))["stage"] == "interrupted_twice")
        assert "Token usage" not in terminal.session.output_text()
        terminal.send_key(PtyKey.CTRL_D)
        assert terminal.wait_for_exit(timeout=15) == 0
        terminal.save_failure_artifacts(directory / "active-exit")
        raw = terminal.session.output_text()
        assert raw.count("Token usage so far:") == 1
        assert published.RESUME in raw
        screen = terminal.screen.snapshot()
        assert "Thinking" not in screen.visible_text and "Retrying" not in screen.visible_text
        assert not screen.cursor.hidden
        facts = json.loads((directory / f"{mode}.json").read_text(encoding="utf-8"))
        assert facts["details"]["interrupt_request_count"] == 1


@pytest.mark.parametrize("entry", ["/quit", "/q", "/exit", "quit", "exit", "/shutdown"])
def test_native_exit_command_interrupts_active_stream_once(deletion_case, entry):
    directory, _plan, probe = deletion_case
    with launch(directory, mode="stream_command") as terminal:
        terminal.wait_for_screen_text("DELETE ACCEPTANCE READY", timeout=15)
        command(terminal, entry)
        assert terminal.wait_for_exit(timeout=15) == 0
        terminal.save_failure_artifacts(directory / "stream-command-exit")
        raw = terminal.session.output_text()
        assert raw.count("Token usage so far:") == 1
        assert published.RESUME in raw
        facts = json.loads((directory / "stream_command.json").read_text(encoding="utf-8"))
        assert facts["details"]["interrupt_request_count"] == 1
        assert facts["details"].get("service_termination_requested", False) == (entry == "/shutdown")


@pytest.mark.parametrize("exit_during_wait", [False, True])
@pytest.mark.parametrize("recovery", [False, True])
def test_delayed_delete_has_no_animation_and_keeps_input_barrier(deletion_case, exit_during_wait, recovery):
    directory, plan, probe = deletion_case
    probe.mode = "lost" if recovery else "delay"
    with launch(directory) as terminal:
        terminal.wait_for_screen_text("DELETE ACCEPTANCE READY", timeout=15)
        confirm(terminal)
        if recovery:
            terminal.wait_for_screen_text("Deletion outcome is unknown.")
            probe.mode = "delay_get"
            (directory / "received").unlink(missing_ok=True)
            command(terminal, f"/delete recover {probe.deletes[0]['request_id']}")
        wait_for((directory / "received").exists)
        for index in range(3):
            time.sleep(0.25)
            terminal.save_failure_artifacts(directory / f"waiting-{index}")
            visible = terminal.screen.snapshot().visible_text
            assert "Deleting session" not in visible and "Thinking" not in visible
            assert not any(character in visible for character in "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")
            assert "Token usage" not in visible
        assert len(probe.deletes) == 1
        if exit_during_wait:
            command(terminal, "/exit")
        else:
            terminal.write_user(b"\r\r")
            (directory / "release").touch()
        assert terminal.wait_for_exit(timeout=15) == 0
        terminal.save_failure_artifacts(directory / "delayed-exit")
        raw = terminal.session.output_text()
        assert raw.count("Token usage") == 1
        assert published.RESUME not in raw
        assert len(probe.deletes) == 1
        if exit_during_wait:
            assert "Session deletion is pending." in raw
            assert f"/delete recover {probe.deletes[0]['request_id']}" in raw
        else:
            verify_new_process(directory)


@pytest.mark.parametrize("failure", ("cancel", "crash", "writer"))
def test_restart_recovers_without_resubmission(deletion_case, failure):
    directory, plan, probe = deletion_case
    backend = store(directory, plan.root)
    writer = None
    if failure == "writer":
        transcripts = ConversationTranscriptStore(directory / "sessions")
        writer = transcripts.writer(transcripts.existing_path_for_session(plan.root.sid), session_id=plan.root.sid)
        writer.open()
    else:
        probe.mode = "delay"
    try:
        with launch(directory) as terminal:
            terminal.wait_for_screen_text("DELETE ACCEPTANCE READY", timeout=15)
            confirm(terminal)
            wait_for((directory / "received").exists)
            pending = backend.pending()[0]
            if failure == "cancel":
                terminal.send_key(PtyKey.CTRL_C)
                terminal.wait_for_screen_text("Deletion was interrupted")
            elif failure == "writer":
                terminal.wait_for_screen_text("history cleanup did not finish")
            terminal.save_failure_artifacts(directory / failure)
            if failure != "crash":
                command(terminal, "/quit")
                assert terminal.wait_for_exit(timeout=15) == 0
    finally:
        if writer is not None:
            writer.close()
        (directory / "release").touch()
    with launch(directory, mode="recovery") as terminal:
        terminal.wait_for_screen_text("DELETE ACCEPTANCE READY", timeout=15)
        command(terminal, f"/delete recover {pending.request_id}")
        terminal.wait_for_screen_text("Session deletion recovered.")
        assert backend.pending() == ()
        terminal.save_failure_artifacts(directory / "recovered")
        command(terminal, "/quit")
        assert terminal.wait_for_exit(timeout=15) == 0
    assert len(probe.deletes) == 1
    assert probe.recoveries == [pending.request_id]
    verify_new_process(directory)
