import json
import os
import shlex
import sys
import time
from pathlib import Path

import pytest

from agent.protocol.json_value import ThawedJsonValue
from agent.protocol.json_value import freeze_json
from agent.protocol.json_value import thaw_object
from tests.pty import PtyKey
from tests.pty import TerminalHarness
from tests.pty import TerminalEnvironment
from tests.pty import TerminalMode
from tests.pty import TerminalSize
from tests.pty import spawn_terminal


pytestmark = pytest.mark.pty_acceptance


def _spawn_tui(
    scenario: str,
    facts_path: Path,
    *,
    size: TerminalSize = TerminalSize(rows=24, columns=100),
    terminal: TerminalEnvironment = TerminalEnvironment(),
):
    """在真实 PTY 中启动产品 TUI 测试场景。"""
    return spawn_terminal(
        [
            sys.executable,
            "-m",
            "tests.pty.tui_scenario",
            scenario,
            str(facts_path),
        ],
        cwd=Path.cwd(),
        env=os.environ,
        size=size,
        terminal=terminal,
        failure_artifact_directory=facts_path.parent / "artifacts",
    )


def _wait_for_tui_ready(terminal: TerminalHarness, scenario: str) -> None:
    """等待 Python 子进程冷启动并发布首个 TUI 业务帧。"""
    terminal.wait_for_screen_text(
        f"PTY TUI READY {scenario}",
        timeout=10.0,
    )


def _read_facts(path: Path) -> dict[str, ThawedJsonValue]:
    """读取并校验子进程发布的场景事实。"""
    loaded = json.loads(path.read_text(encoding="utf-8"))
    return thaw_object(freeze_json(loaded, field_name="PTY TUI facts"), field_name="PTY TUI facts")


def _wait_for_stage(
    path: Path,
    expected: str,
    *,
    timeout: float = 10.0,
) -> dict[str, ThawedJsonValue]:
    """等待子进程原子发布指定业务阶段。"""
    deadline = time.monotonic() + timeout
    while True:
        if path.exists():
            try:
                facts = _read_facts(path)
            except (OSError, json.JSONDecodeError):
                facts = None
            if facts is not None and facts.get("stage") == expected:
                return facts
        if time.monotonic() >= deadline:
            raise TimeoutError(f"timed out waiting for PTY TUI stage {expected!r}")
        time.sleep(0.01)


def _wait_for_mode_count(
    terminal: TerminalHarness,
    mode: TerminalMode,
    minimum: int,
    *,
    timeout: float = 10.0,
) -> None:
    """等待指定终端模式事件达到给定数量。"""
    deadline = time.monotonic() + timeout
    while True:
        count = sum(
            event.mode is mode
            for event in terminal.mode_events
        )
        if count >= minimum:
            return None
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"timed out waiting for {minimum} {mode.value} events; "
                f"observed={count}"
            )
        time.sleep(0.01)


def _submissions(facts: dict[str, ThawedJsonValue]) -> list[dict[str, ThawedJsonValue]]:
    """返回经过结构校验的提交事实列表。"""
    submissions = facts.get("submissions")
    if not isinstance(submissions, list):
        raise TypeError("PTY TUI submissions must be a list")
    result: list[dict[str, ThawedJsonValue]] = []
    for submission in submissions:
        if not isinstance(submission, dict):
            raise TypeError("PTY TUI submission must be an object")
        result.append(submission)
    return result


def _details(facts: dict[str, ThawedJsonValue]) -> dict[str, ThawedJsonValue]:
    """返回经过结构校验的场景明细。"""
    details = facts.get("details")
    if not isinstance(details, dict):
        raise TypeError("PTY TUI details must be an object")
    return details


@pytest.mark.parametrize("phase", (
    "early", "thinking", "streaming", "tool", "sky", "provider_retry",
    "terminal_wait", "slow_ack", "response_lost", "timeout",
    "scrollback", "resize",
))
def test_ctrl_c_feedback_precedes_remote_settlement(
    tmp_path: Path,
    phase: str,
    record_property,
) -> None:
    """实际按键到终端提示须小于 500ms，旧轮事件及慢终态不能恢复动画。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui(f"interrupt_feedback_{phase}", facts_path) as terminal:
        _wait_for_stage(facts_path, "feedback_ready")
        _wait_for_tui_ready(terminal, f"interrupt_feedback_{phase}")
        if phase == "scrollback":
            facts_path.with_suffix(".handoff").write_text("start", encoding="ascii")
            _wait_for_stage(facts_path, "feedback_handoff")
        elif phase == "resize":
            terminal.resize(TerminalSize(rows=24, columns=60))
        started = time.perf_counter()
        terminal.send_key(PtyKey.CTRL_C)
        if phase == "scrollback":
            facts_path.with_suffix(".resume").write_text("resume", encoding="ascii")
        feedback = terminal.wait_for_screen_text("Conversation interrupted", timeout=0.5)
        elapsed_ms = (time.perf_counter() - started) * 1000
        assert "Conversation interrupted" in feedback.visible_text
        record_property("interrupt_feedback_ms", round(elapsed_ms, 2))
        _wait_for_stage(facts_path, "feedback_pending")
        for _ in range(3):
            terminal.send_key(PtyKey.CTRL_C)
        time.sleep(0.15)
        assert "Thinking" not in terminal.screen.snapshot().visible_text
        terminal.write_user_text("next after interrupt")
        terminal.send_key(PtyKey.ENTER)
        terminal.wait_for_screen_text("next after interrupt", timeout=0.5)
        terminal.write_user_text("third query")
        terminal.send_key(PtyKey.ENTER)
        terminal.wait_for_screen_text("third query", timeout=0.5)
        deadline = started + 3.5
        while time.perf_counter() < deadline:
            screen = terminal.screen.snapshot().visible_text
            assert screen.count("Conversation interrupted") == 1
            assert screen.count("next after interrupt") == 1
            assert screen.count("third query") == 1
            for stale in (
                "Thinking", "Calling", "Inspecting window · Running", "Reconnecting", "Retrying", "Waiting",
                "LATE OUTPUT MUST STAY HIDDEN", "long-running command",
            ):
                assert stale not in screen
            time.sleep(0.05)
        assert _read_facts(facts_path)["stage"] == "feedback_pending"
        facts_path.with_suffix(".terminal").write_text("release", encoding="ascii")
        facts = _wait_for_stage(facts_path, "feedback_restored")
        details = _details(facts)
        assert details["pending_before_terminal"] is True
        assert details["queued_before_terminal"] is True
        assert details["steer_requests"] == 0
        assert details["accepted_interrupts"] == 1
        suppressed_frames = details["suppressed_frames"]
        assert isinstance(suppressed_frames, int) and suppressed_frames > 0
        assert details["stale_frames"] == []
        assert details["restored_draft"] == "next after interrupt\nthird query"
        terminal.send_key(PtyKey.ENTER)
        facts = _wait_for_stage(facts_path, "feedback_settled")
        terminal.wait_for_screen_text("Thinking")
        screen = terminal.screen.snapshot().visible_text
        assert screen.count("Conversation interrupted") == 1
        assert screen.count("next after interrupt") == 1
        assert screen.count("third query") == 1
        details = _details(facts)
        assert details["follow_up"] == "next after interrupt\nthird query"
        facts_path.with_suffix(".ack").write_text("observed", encoding="ascii")
        assert terminal.wait_for_exit(timeout=10.0) == 0


@pytest.mark.parametrize("phase", ("exit_pending", "exit_settled"))
def test_second_ctrl_c_depends_on_settlement_not_press_count(
    tmp_path: Path,
    phase: str,
) -> None:
    facts_path = tmp_path / "facts.json"
    with _spawn_tui(f"interrupt_feedback_{phase}", facts_path) as terminal:
        _wait_for_stage(facts_path, "feedback_ready")
        terminal.wait_for_screen_text("Thinking")
        terminal.send_key(PtyKey.CTRL_C)
        terminal.wait_for_screen_text("Conversation interrupted", timeout=0.5)
        _wait_for_stage(facts_path, "feedback_pending")
        if phase == "exit_settled":
            facts_path.with_suffix(".terminal").write_text("release", encoding="ascii")
            _wait_for_stage(facts_path, "feedback_restored")
        terminal.send_key(PtyKey.CTRL_C)
        if phase == "exit_pending":
            time.sleep(0.15)
            assert _read_facts(facts_path)["stage"] == "feedback_pending"
            assert terminal.screen.snapshot().visible_text.count("Conversation interrupted") == 1
            terminal.send_key(PtyKey.CTRL_D)
        assert terminal.wait_for_exit(timeout=2.0) == 0


@pytest.mark.parametrize(
    ("scenario", "key"),
    (
        pytest.param("idle_enter", PtyKey.ENTER, id="enter"),
        pytest.param("idle_tab", PtyKey.TAB, id="tab"),
    ),
)
def test_idle_submit_keys_deliver_exactly_once(
    tmp_path: Path,
    scenario: str,
    key: PtyKey,
) -> None:
    """验证空闲 Enter 和普通文本 Tab 都只形成一次输入事实。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui(scenario, facts_path) as terminal:
        _wait_for_tui_ready(terminal, scenario)
        terminal.write_user_text("hello from PTY")
        terminal.send_key(key)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    assert facts["stage"] == "complete"
    assert [item["value"] for item in _submissions(facts)] == [
        "hello from PTY"
    ]


@pytest.mark.parametrize(
    "newline_sequence",
    (
        pytest.param(b"\x1b[109;5u", id="ctrl-m"),
        pytest.param(b"\x1b[13;2u", id="shift-enter"),
    ),
)
def test_enhanced_newline_keys_use_real_tui_terminal_lifecycle(
    tmp_path: Path,
    newline_sequence: bytes,
) -> None:
    """验证增强键经真实 PTY 插入换行且退出恢复终端模式。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("idle_enter", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "idle_enter")
        terminal.wait_for_modes({
            TerminalMode.KEYBOARD_ENHANCEMENT_ENABLED,
        })
        terminal.write_user_text("first")
        terminal.write_user(newline_sequence)
        terminal.write_user_text("second")
        terminal.send_key(PtyKey.ENTER)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)
        mode_events = terminal.mode_events

    assert [item["value"] for item in _submissions(facts)] == [
        "first\nsecond"
    ]
    modes = [event.mode for event in mode_events]
    assert TerminalMode.KEYBOARD_ENHANCEMENT_RESTORED in modes
    assert modes.index(TerminalMode.KEYBOARD_ENHANCEMENT_ENABLED) < (
        modes.index(TerminalMode.KEYBOARD_ENHANCEMENT_RESTORED)
    )


def test_enhanced_ctrl_backspace_edits_real_tui_composer(tmp_path: Path) -> None:
    """验证增强 Ctrl+Backspace 经真实 PTY 删除前一个单词。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("idle_enter", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "idle_enter")
        terminal.write_user_text("first second")
        terminal.write_user(b"\x1b[127;5u")
        terminal.send_key(PtyKey.ENTER)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    assert [item["value"] for item in _submissions(facts)] == ["first"]


def test_tab_completion_precedes_submission(tmp_path: Path) -> None:
    """验证 slash 候选优先于 Tab 提交并由后续 Enter 分派。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("completion_tab", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "completion_tab")
        terminal.write_user_text("/f")
        terminal.send_key(PtyKey.TAB)
        _wait_for_stage(facts_path, "completion_applied")
        terminal.wait_for_screen_text("/fork")
        terminal.send_key(PtyKey.ENTER)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    submissions = _submissions(facts)
    assert len(submissions) == 1
    assert submissions[0]["value"] == "/fork"


@pytest.mark.parametrize(
    ("scenario", "query", "candidate", "expected"),
    (
        ("completion_skill", "$bro", "browser", "$browser "),
        (
            "completion_file",
            "@tui_scen",
            "tui_scenario.py",
            f"{Path('tests/pty/tui_scenario.py')} ",
        ),
    ),
)
def test_tab_prioritizes_skill_and_file_completion(
    tmp_path: Path,
    scenario: str,
    query: str,
    candidate: str,
    expected: str,
) -> None:
    """验证 skill 和文件候选打开时 Tab 只应用候选。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui(scenario, facts_path) as terminal:
        _wait_for_tui_ready(terminal, scenario)
        terminal.write_user_text(query)
        terminal.wait_for_screen_text(candidate)
        terminal.send_key(PtyKey.TAB)
        _wait_for_stage(facts_path, "completion_applied")
        terminal.wait_for_screen_text(expected.strip())
        terminal.send_key(PtyKey.ENTER)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    assert [item["value"] for item in _submissions(facts)] == [expected.strip()]


def test_active_enter_steers_and_tab_queues(tmp_path: Path) -> None:
    """验证活动 Turn 中 Enter、Tab 和 Shell Tab 的所有权互不混淆。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("active_inputs", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "active_inputs")
        _wait_for_stage(facts_path, "accepting")
        terminal.write_user_text("steer through enter")
        terminal.send_key(PtyKey.ENTER)
        terminal.wait_for_screen_text("steer through enter")

        terminal.write_user_text("queue through tab")
        terminal.send_key(PtyKey.TAB)
        terminal.wait_for_screen_text("Queued follow-up inputs")

        terminal.write_user_text("!echo should-not-run")
        terminal.send_key(PtyKey.TAB)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    submissions = _submissions(facts)
    assert [(item["value"], item["queue_only"]) for item in submissions] == [
        ("steer through enter", False),
        ("queue through tab", True),
        ("! echo should-not-run", True),
    ]
    assert submissions[-1]["shell_mode"] is True
    details = _details(facts)
    assert details["steer_request_count"] == 1
    assert details["interrupt_request_count"] == 0
    assert details["queued_active"] is True
    assert details["pending_active"] is False


def test_enter_queues_when_turn_is_not_steerable(tmp_path: Path) -> None:
    """验证中断阶段的真实 Enter 不会误发 steer。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("non_steer_enter", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "non_steer_enter")
        _wait_for_stage(facts_path, "accepting")
        queued_text = "next\nturn🙂\n" + ("q" * 8192)
        terminal.write_user(
            b"\x1b[200~" + queued_text.encode("utf-8") + b"\x1b[201~"
        )
        terminal.wait_for_screen_text("[Pasted Content")
        terminal.send_key(PtyKey.ENTER)
        _wait_for_stage(facts_path, "queued")
        terminal.wait_for_screen_text("Queued follow-up inputs")
        facts_path.with_suffix(".ack").write_text("screen-observed", encoding="ascii")

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    submissions = _submissions(facts)
    assert [(item["value"], item["queue_only"]) for item in submissions] == [
        (queued_text, False)
    ]
    assert submissions[0]["paste_values"] == [queued_text]
    assert submissions[0]["attachments"] == [
        {"kind": "image", "name": "queued.png"}
    ]
    assert submissions[0]["extras"] == {"source": "selection"}
    details = _details(facts)
    assert details["steer_request_count"] == 0
    assert details["interrupt_request_count"] == 1
    assert details["queued_active"] is True


def test_ctrl_c_with_draft_only_clears_draft(tmp_path: Path) -> None:
    """验证活动 Turn 首次 Ctrl-C 优先清草稿且不调用中断。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("ctrl_c_draft", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "ctrl_c_draft")
        _wait_for_stage(facts_path, "accepting")
        terminal.write_user_text("unfinished draft")
        terminal.wait_for_screen_text("unfinished draft")
        terminal.send_key(PtyKey.CTRL_C)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["draft_cleared"] is True
    assert details["interrupt_invocations"] == 0


@pytest.mark.parametrize(
    "scenario",
    (
        "ctrl_c_early",
        "ctrl_c_thinking",
        "ctrl_c_streaming",
        "ctrl_c_tool",
        "ctrl_c_retry",
        "ctrl_c_terminal_wait",
        "ctrl_c_late",
        "ctrl_c_stream_closed",
    ),
)
def test_repeated_ctrl_c_keeps_turn_and_ctrl_d_exits(
    tmp_path: Path,
    scenario: str,
) -> None:
    """验证各个活动、恢复及终态阶段的 Ctrl-C 均幂等收敛。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui(scenario, facts_path) as terminal:
        _wait_for_tui_ready(terminal, scenario)
        _wait_for_stage(facts_path, "accepting")
        snapshot = terminal.wait_for_screen_text("test-model")
        footer_row = next(
            row for row, line in enumerate(snapshot.visible_lines)
            if "test-model" in line
        )
        footer = snapshot.visible_lines[footer_row]
        model_column = footer.index("test-model")
        footer_cell = terminal.screen.cell(footer_row, model_column)
        terminal.send_key(PtyKey.CTRL_C)
        _wait_for_stage(facts_path, "interrupted_once")
        terminal.send_key(PtyKey.CTRL_C)
        _wait_for_stage(facts_path, "interrupted_twice")
        assert not terminal.session.output_closed
        assert "again to exit" not in terminal.session.output_text()
        snapshot = terminal.screen.snapshot()
        assert snapshot.visible_lines[footer_row] == footer
        current_cell = terminal.screen.cell(footer_row, model_column)
        assert current_cell.foreground == footer_cell.foreground
        assert current_cell.background == footer_cell.background
        terminal.save_failure_artifacts(tmp_path / "interrupt-recording")
        terminal.send_key(PtyKey.CTRL_D)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["exit_kind"] == "eof"
    assert details["interrupt_invocations"] == 3
    expected_remote_count = 0 if scenario == "ctrl_c_late" else 1
    assert details["interrupt_request_count"] == expected_remote_count
    if scenario == "ctrl_c_early":
        assert details["request_attempts_before_turn_started"] == 1
    phase = scenario.removeprefix("ctrl_c_")
    if phase in {"thinking", "streaming", "tool", "retry", "terminal_wait"}:
        assert details["surface_phase"] == phase
        expected_surface_text = {
            "thinking": "Thinking",
            "streaming": "partial response",
            "tool": "Thinking",
            "retry": "Retrying",
            "terminal_wait": "Waiting for background terminal",
        }[phase]
        assert expected_surface_text in details["surface_text"]


def test_idle_ctrl_c_exits_with_one_keypress(tmp_path: Path) -> None:
    """验证空闲 Ctrl-C 无需额外按键即可结束会话。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("ctrl_c_idle", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "ctrl_c_idle")
        _wait_for_stage(facts_path, "accepting")
        terminal.send_key(PtyKey.CTRL_C)
        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)
        assert "again to exit" not in terminal.session.output_text()
        assert not terminal.screen.snapshot().cursor.hidden
    assert _details(facts)["exit_kind"] == "interrupt"


def test_ctrl_d_exits_active_turn_observation(tmp_path: Path) -> None:
    """验证活动 Turn 的空草稿 Ctrl-D 直接退出本地观察。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("ctrl_d_active", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "ctrl_d_active")
        _wait_for_stage(facts_path, "accepting")
        terminal.send_key(PtyKey.CTRL_D)
        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["exit_kind"] == "eof"
    assert details["interrupt_invocations"] == 1
    assert details["interrupt_request_count"] == 1


@pytest.mark.parametrize(
    "restore_key",
    (
        pytest.param(PtyKey.ALT_UP, id="alt-up"),
        pytest.param(b"\x1b[1;2D", id="shift-left"),
    ),
)
def test_edit_last_queued_message_restores_once(
    tmp_path: Path,
    restore_key: PtyKey | bytes,
) -> None:
    """验证队尾消息删除、恢复和编辑后 Enter 重交付均恰好一次。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("queue_edit", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "queue_edit")
        _wait_for_stage(facts_path, "accepting")
        terminal.write_user_text("edit once")
        terminal.send_key(PtyKey.TAB)
        terminal.wait_for_screen_text("Queued follow-up inputs")
        _wait_for_stage(facts_path, "queued")
        if isinstance(restore_key, PtyKey):
            terminal.send_key(restore_key)
        else:
            terminal.write_user(restore_key)
        _wait_for_stage(facts_path, "restored")
        terminal.write_user_text(" revised")
        terminal.send_key(PtyKey.ENTER)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    submissions = _submissions(facts)
    assert [(item["editable_text"], item["queue_only"]) for item in submissions] == [
        ("edit once", True),
        ("edit once revised", False),
    ]
    details = _details(facts)
    assert details["queued_active"] is False
    assert details["steer_request_count"] == 1


def test_editor_alt_keys_and_yank_use_real_terminal(tmp_path: Path) -> None:
    """验证 Alt 单词编辑和 Ctrl-Y 不被终端层截获。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("editor_keys", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "editor_keys")
        terminal.write_user_text("one two three")
        _wait_for_stage(facts_path, "editor_input")
        terminal.send_key(PtyKey.ALT_B)
        _wait_for_stage(facts_path, "word_left")
        terminal.send_key(PtyKey.ALT_F)
        _wait_for_stage(facts_path, "word_right")
        terminal.send_key(PtyKey.ALT_B)
        _wait_for_stage(facts_path, "word_delete_ready")
        terminal.send_key(PtyKey.ALT_D)
        _wait_for_stage(facts_path, "word_deleted")
        terminal.send_key(PtyKey.CTRL_Y)
        facts = _wait_for_stage(facts_path, "editor_complete")
        facts_path.with_suffix(".ack").write_text(
            "editor-observed",
            encoding="ascii",
        )

        assert terminal.wait_for_exit(timeout=10.0) == 0

    assert _details(facts)["editor_cursor"] == len("one two three")
    assert _submissions(facts) == []


def test_ctrl_z_does_not_modify_composer_input(tmp_path: Path) -> None:
    """验证 Ctrl-Z 不执行编辑器 Undo，也不插入控制字符。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("ctrl_z", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "ctrl_z")
        terminal.write_user_text("draft")
        _wait_for_stage(facts_path, "ctrl_z_ready")
        terminal.send_key(PtyKey.CTRL_Z)
        time.sleep(0.1)
        terminal.write_user_text("x")
        facts = _wait_for_stage(facts_path, "ctrl_z_resumed")
        facts_path.with_suffix(".ack").write_text(
            "ctrl-z-observed",
            encoding="ascii",
        )

        assert terminal.wait_for_exit(timeout=10.0) == 0

    assert _details(facts) == {
        "ctrl_z_text": "draftx",
        "ctrl_z_cursor": len("draftx"),
    }
    assert _submissions(facts) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX job control only")
def test_ctrl_z_suspends_and_fg_restores_real_tui(tmp_path: Path) -> None:
    """验证交互式 Shell 中 Ctrl-Z 真正挂起并由 fg 恢复 TUI。"""
    facts_path = tmp_path / "facts.json"
    environment = dict(os.environ)
    environment["PS1"] = "PTY-JOB-SHELL> "
    environment["PROMPT_COMMAND"] = ""
    command = shlex.join((
        sys.executable,
        "-m",
        "tests.pty.tui_scenario",
        "ctrl_z",
        str(facts_path),
    ))
    with spawn_terminal(
        ("/bin/bash", "--noprofile", "--norc", "-i"),
        cwd=Path.cwd(),
        env=environment,
        size=TerminalSize(rows=24, columns=100),
        failure_artifact_directory=facts_path.parent / "artifacts",
    ) as terminal:
        terminal.wait_for_screen_text("PTY-JOB-SHELL>", timeout=10.0)
        terminal.write_user_text(command)
        terminal.send_key(PtyKey.ENTER)
        _wait_for_tui_ready(terminal, "ctrl_z")
        terminal.write_user_text("draft")
        _wait_for_stage(facts_path, "ctrl_z_ready")

        enabled_before = sum(
            event.mode is TerminalMode.KEYBOARD_ENHANCEMENT_ENABLED
            for event in terminal.mode_events
        )
        restored_before = sum(
            event.mode is TerminalMode.KEYBOARD_ENHANCEMENT_RESTORED
            for event in terminal.mode_events
        )
        terminal.send_key(PtyKey.CTRL_Z)
        terminal.wait_for_screen_text("Stopped", timeout=10.0)
        _wait_for_mode_count(
            terminal,
            TerminalMode.KEYBOARD_ENHANCEMENT_RESTORED,
            restored_before + 1,
        )

        terminal.write_user_text("fg")
        terminal.send_key(PtyKey.ENTER)
        _wait_for_mode_count(
            terminal,
            TerminalMode.KEYBOARD_ENHANCEMENT_ENABLED,
            enabled_before + 1,
        )
        terminal.write_user_text("x")
        facts = _wait_for_stage(facts_path, "ctrl_z_resumed")
        facts_path.with_suffix(".ack").write_text(
            "ctrl-z-resumed",
            encoding="ascii",
        )
        terminal.wait_for_screen_text("PTY-JOB-SHELL>", timeout=10.0)
        terminal.write_user_text("exit")
        terminal.send_key(PtyKey.ENTER)

        assert terminal.wait_for_exit(timeout=10.0) == 0

    assert _details(facts) == {
        "ctrl_z_text": "draftx",
        "ctrl_z_cursor": len("draftx"),
    }
    assert _submissions(facts) == []


def test_ctrl_s_history_search_is_not_stopped_by_terminal_flow_control(
    tmp_path: Path,
) -> None:
    """验证 Ctrl-S 到达历史搜索，不触发 POSIX 终端软件流控。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("history_search_keys", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "history_search_keys")
        terminal.write_user_text("draft")
        _wait_for_stage(facts_path, "history_input")
        terminal.send_key(PtyKey.CTRL_R)
        _wait_for_stage(facts_path, "history_open")
        terminal.write_user_text("alpha")
        _wait_for_stage(facts_path, "history_newest")
        terminal.send_key(PtyKey.CTRL_R)
        _wait_for_stage(facts_path, "history_older")
        terminal.send_key(PtyKey.CTRL_S)
        _wait_for_stage(facts_path, "history_newer")
        terminal.send_key(PtyKey.ESCAPE)
        facts = _wait_for_stage(facts_path, "history_restored")
        facts_path.with_suffix(".ack").write_text(
            "history-observed",
            encoding="ascii",
        )

        assert terminal.wait_for_exit(timeout=10.0) == 0

    assert _details(facts)["history_restored_cursor"] == len("draft")


def test_reasoning_effort_shortcuts_use_real_terminal_events(
    tmp_path: Path,
) -> None:
    """验证 Alt 与 Shift 快捷键均只调整一次且不修改草稿。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("reasoning_effort_keys", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "reasoning_effort_keys")
        terminal.write_user_text("effort draft")
        _wait_for_stage(facts_path, "effort_input")
        terminal.send_key(PtyKey.ALT_PERIOD)
        _wait_for_stage(facts_path, "alt_raise")
        terminal.send_key(PtyKey.SHIFT_UP)
        _wait_for_stage(facts_path, "shift_raise")
        terminal.send_key(PtyKey.SHIFT_DOWN)
        _wait_for_stage(facts_path, "shift_lower")
        terminal.send_key(PtyKey.ALT_COMMA)
        facts = _wait_for_stage(facts_path, "effort_complete")
        facts_path.with_suffix(".ack").write_text(
            "effort-observed",
            encoding="ascii",
        )

        assert terminal.wait_for_exit(timeout=10.0) == 0

    assert _details(facts)["effort_sequence"] == [
        "high",
        "xhigh",
        "high",
        "medium",
    ]
    assert _details(facts)["effort_draft"] == "effort draft"
    assert _submissions(facts) == []
    assert _submissions(facts) == []


def test_interrupt_restores_all_input_layers_in_order(tmp_path: Path) -> None:
    """验证真实 Ctrl-C 后各输入层恢复到编辑器的顺序和唯一性。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("interrupt_restore_order", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "interrupt_restore_order")
        _wait_for_stage(facts_path, "accepting")
        terminal.send_key(PtyKey.CTRL_C)
        _wait_for_stage(facts_path, "interrupted")
        terminal.write_user_text("current draft")
        _wait_for_stage(facts_path, "restored")
        terminal.wait_for_screen_text("current draft")
        facts_path.with_suffix(".ack").write_text("screen-observed", encoding="ascii")

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["restored_text"] == (
        "rejected steer\npending steer\ntab follow up\ncurrent draft"
    )
    assert details["pending_active"] is False
    assert details["rejected_active"] is False
    assert details["queued_active"] is False


def test_nested_surfaces_consume_keys_before_composer(tmp_path: Path) -> None:
    """验证补全和记录页按键不会改写其下方主输入草稿。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("nested_surfaces", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "nested_surfaces")
        terminal.write_user_text("/f")
        terminal.wait_for_screen_text("fork")
        _wait_for_stage(facts_path, "completion_open")
        terminal.send_key(PtyKey.ESCAPE)
        _wait_for_stage(facts_path, "completion_closed")
        terminal.write_user(b"\x14")
        _wait_for_stage(facts_path, "transcript_open")
        terminal.wait_for_screen_text("T R A N S C R I P T")
        terminal.send_key(PtyKey.PAGE_DOWN)
        terminal.write_user(b"\x14")
        _wait_for_stage(facts_path, "surfaces_consumed")
        facts_path.with_suffix(".ack").write_text(
            "surfaces-observed",
            encoding="ascii",
        )

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["draft_after_completion"] == "/f"
    assert details["draft_during_transcript"] == "/f"
    assert details["draft_after_transcript"] == "/f"


def test_approval_surface_consumes_key_before_composer(tmp_path: Path) -> None:
    """验证审批快捷键只形成决策且保留下方主输入草稿。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("approval_surface", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "approval_surface")
        terminal.write_user_text("draft remains")
        _wait_for_stage(facts_path, "approval_open")
        terminal.wait_for_screen_text("Would you like to run")
        terminal.write_user_text("y")
        _wait_for_stage(facts_path, "approval_consumed")
        facts_path.with_suffix(".ack").write_text(
            "approval-observed",
            encoding="ascii",
        )

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["approval_decision"] == "accept"
    assert details["draft_after_approval"] == "draft remains"
    assert details["composer_submission_count"] == 0


@pytest.mark.parametrize(
    ("scenario", "key_sequence", "expected"),
    (
        pytest.param("approval_command", (b"y",), "accept", id="command-yes"),
        pytest.param(
            "approval_command",
            (b"a",),
            "acceptForSession",
            id="command-session",
        ),
        pytest.param("approval_command", (b"d",), "decline", id="command-decline"),
        pytest.param(
            "approval_command",
            (PtyKey.ESCAPE,),
            "cancel",
            id="command-escape-cancel",
        ),
        pytest.param("approval_command", (b"n",), "cancel", id="command-no-cancel"),
        pytest.param(
            "approval_command",
            (PtyKey.CTRL_C,),
            "cancel",
            id="command-ctrl-c-cancel",
        ),
        pytest.param(
            "approval_command",
            (PtyKey.CTRL_D, b"y"),
            "accept",
            id="command-ctrl-d-stays-modal",
        ),
        pytest.param(
            "approval_command",
            (PtyKey.CTRL_N, PtyKey.ENTER),
            "acceptForSession",
            id="command-select-next",
        ),
        pytest.param(
            "approval_command",
            (PtyKey.CTRL_P, PtyKey.ENTER),
            "cancel",
            id="command-select-previous",
        ),
        pytest.param(
            "approval_command",
            (b"2",),
            "acceptForSession",
            id="command-number",
        ),
        pytest.param(
            "approval_amendment",
            (b"p",),
            "acceptWithExecpolicyAmendment",
            id="command-persist-amendment",
        ),
        pytest.param("approval_patch", (b"y",), "accept", id="patch-yes"),
        pytest.param("approval_patch", (b"d",), "decline", id="patch-decline"),
        pytest.param(
            "approval_permissions",
            (b"y",),
            "grantForTurn",
            id="permissions-turn",
        ),
        pytest.param(
            "approval_permissions",
            (b"a",),
            "grantForSession",
            id="permissions-session",
        ),
        pytest.param(
            "approval_permissions",
            (b"r",),
            "grantForTurnWithStrictAutoReview",
            id="permissions-strict",
        ),
        pytest.param(
            "approval_permissions",
            (PtyKey.ESCAPE,),
            "decline",
            id="permissions-escape-decline",
        ),
        pytest.param(
            "approval_permissions",
            (b"d",),
            "decline",
            id="permissions-deny",
        ),
        pytest.param("approval_network", (b"y",), "accept", id="network-once"),
        pytest.param(
            "approval_network",
            (b"a",),
            "acceptForSession",
            id="network-session",
        ),
        pytest.param(
            "approval_network",
            (b"p",),
            "applyNetworkPolicyAmendment",
            id="network-persist",
        ),
        pytest.param("approval_network", (b"d",), "decline", id="network-decline"),
        pytest.param("approval_mcp", (b"y",), "accept", id="mcp-yes"),
        pytest.param("approval_mcp", (b"n",), "decline", id="mcp-decline"),
        pytest.param("approval_mcp", (b"c",), "cancel", id="mcp-cancel"),
        pytest.param(
            "approval_mcp",
            (PtyKey.ESCAPE,),
            "cancel",
            id="mcp-escape-cancel",
        ),
    ),
)
def test_approval_key_matrix_is_modal_and_exactly_once(
    tmp_path: Path,
    scenario: str,
    key_sequence: tuple[PtyKey | bytes, ...],
    expected: str,
) -> None:
    """验证审批类别的正式快捷键经真实 PTY 只形成一个决策。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui(scenario, facts_path) as terminal:
        _wait_for_tui_ready(terminal, scenario)
        terminal.write_user_text("draft remains")
        _wait_for_stage(facts_path, "approval_open")
        for key in key_sequence:
            if isinstance(key, PtyKey):
                terminal.send_key(key)
            else:
                terminal.write_user(key)
        _wait_for_stage(facts_path, "approval_consumed")
        facts_path.with_suffix(".ack").write_text("approval-observed", encoding="ascii")

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["approval_decision"] == expected
    assert details["draft_after_approval"] == "draft remains"
    assert details["composer_submission_count"] == 0
    assert _submissions(facts) == []


@pytest.mark.parametrize(
    "details_key",
    (
        pytest.param(PtyKey.CTRL_A, id="ctrl-a"),
        pytest.param(b"\x1b[97;6u", id="ctrl-shift-a"),
    ),
)
def test_approval_details_pager_returns_to_same_modal_surface(
    tmp_path: Path,
    details_key: PtyKey | bytes,
) -> None:
    """验证审批详情页关闭后恢复原审批，且快捷键不穿透主输入。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("approval_details", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "approval_details")
        terminal.write_user_text("draft remains")
        _wait_for_stage(facts_path, "approval_open")
        if isinstance(details_key, PtyKey):
            terminal.send_key(details_key)
        else:
            terminal.write_user(details_key)
        _wait_for_stage(facts_path, "approval_pager_open")
        terminal.write_user_text("q")
        _wait_for_stage(facts_path, "approval_pager_closed")
        terminal.write_user_text("y")
        _wait_for_stage(facts_path, "approval_consumed")
        facts_path.with_suffix(".ack").write_text("approval-observed", encoding="ascii")

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["approval_decision"] == "accept"
    assert details["draft_after_approval"] == "draft remains"
    assert details["composer_submission_count"] == 0


@pytest.mark.parametrize("searchable", (False, True), ids=("list", "search"))
def test_menu_navigation_is_modal_and_preserves_composer(
    tmp_path: Path,
    searchable: bool,
) -> None:
    """验证列表导航和搜索文本均由菜单消费，底层草稿不变。"""
    scenario = "searchable_menu_surface" if searchable else "menu_surface"
    facts_path = tmp_path / "facts.json"
    with _spawn_tui(scenario, facts_path) as terminal:
        _wait_for_tui_ready(terminal, scenario)
        terminal.write_user_text("draft remains")
        _wait_for_stage(facts_path, "menu_open")
        if searchable:
            terminal.write_user_text("jk")
            _wait_for_stage(facts_path, "menu_query")
            terminal.send_key(PtyKey.CTRL_N)
        else:
            terminal.write_user_text("j")
        _wait_for_stage(facts_path, "menu_moved")
        terminal.send_key(PtyKey.ENTER)
        _wait_for_stage(facts_path, "menu_consumed")
        facts_path.with_suffix(".ack").write_text("menu-observed", encoding="ascii")

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["menu_result"] == "second"
    assert details["draft_after_menu"] == "draft remains"
    assert details.get("menu_query", "jk") == "jk"
    assert _submissions(facts) == []


@pytest.mark.parametrize(
    ("size", "terminal"),
    (
        pytest.param(
            TerminalSize(rows=28, columns=80),
            TerminalEnvironment(),
            id="80x28",
        ),
        pytest.param(
            TerminalSize(rows=22, columns=44),
            TerminalEnvironment(),
            id="44x22",
        ),
        pytest.param(
            TerminalSize(rows=18, columns=36),
            TerminalEnvironment(),
            id="36x18",
        ),
        pytest.param(
            TerminalSize(rows=28, columns=80),
            TerminalEnvironment(no_color=True),
            id="80x28-no-color",
        ),
    ),
)
def test_delete_confirmation_matches_native_tty_menu_layout_and_keys(
    tmp_path: Path,
    size: TerminalSize,
    terminal: TerminalEnvironment,
) -> None:
    """验证删除菜单在真实 TTY 中对齐、默认取消并消费方向键与 Enter。"""
    facts_path = tmp_path / "facts.json"
    scenario = "delete_confirmation"
    with _spawn_tui(scenario, facts_path, size=size, terminal=terminal) as pty:
        _wait_for_tui_ready(pty, scenario)
        pty.wait_for_screen_text("Delete this session?")
        pty.wait_for_screen_text("Cannot be undone.")
        _wait_for_stage(facts_path, "delete_menu_open")
        pty.write_user(b"\x1b[B")
        _wait_for_stage(facts_path, "delete_menu_moved")
        pty.send_key(PtyKey.ENTER)
        _wait_for_stage(facts_path, "delete_menu_consumed")
        facts_path.with_suffix(".ack").write_text(
            "delete-menu-observed",
            encoding="ascii",
        )

        assert pty.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["delete_confirmed"] is True


def test_delete_confirmation_preserves_visible_choice_on_resize(tmp_path: Path) -> None:
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("delete_confirmation", facts_path) as pty:
        pty.wait_for_screen_text("› 1. No, keep this session")
        pty.resize(TerminalSize(rows=7, columns=20))
        before = pty.wait_for_screen_text("› 1. Keep")
        assert "Cannot undo" in before.visible_text
        pty.write_user(b"\x1b[B")
        after = pty.wait_for_screen_text("› 2. Delete")
        for anchor in ("Delete?", "Cannot undo", "esc"):
            assert next(i for i, line in enumerate(before.visible_lines) if anchor in line) == next(
                i for i, line in enumerate(after.visible_lines) if anchor in line
            )
        pty.resize(TerminalSize(rows=18, columns=88))
        pty.wait_for_screen_text("› 2. Yes, delete and exit")
        pty.send_key(PtyKey.ESCAPE)
        _wait_for_stage(facts_path, "delete_menu_consumed")
        facts_path.with_suffix(".ack").write_text("observed", encoding="ascii")
        assert pty.wait_for_exit(timeout=10) == 0
    assert _details(_read_facts(facts_path))["delete_confirmed"] is False


@pytest.mark.parametrize(
    ("scenario", "key"),
    (
        ("delete_confirmation_escape", PtyKey.ESCAPE),
        ("delete_confirmation_ctrl_c", PtyKey.CTRL_C),
    ),
)
def test_delete_confirmation_cancel_keys_keep_session_open(
    tmp_path: Path,
    scenario: str,
    key: PtyKey,
) -> None:
    """验证删除菜单的 Esc 和 Ctrl+C 都取消确认且不形成删除决定。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui(scenario, facts_path) as pty:
        _wait_for_tui_ready(pty, scenario)
        pty.wait_for_screen_text("Delete this session?")
        _wait_for_stage(facts_path, "delete_menu_open")
        pty.send_key(key)
        _wait_for_stage(facts_path, "delete_menu_consumed")
        facts_path.with_suffix(".ack").write_text(
            "delete-menu-cancel-observed",
            encoding="ascii",
        )

        assert pty.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    assert _details(facts)["delete_confirmed"] is False


def test_export_filename_has_real_cursor_and_submits_edited_value(
    tmp_path: Path,
) -> None:
    """验证生产导出文件名表面在真实 PTY 中显示并移动终端光标。"""
    scenario = "export_filename"
    facts_path = tmp_path / "facts.json"
    with _spawn_tui(scenario, facts_path) as terminal:
        _wait_for_tui_ready(terminal, scenario)
        _wait_for_stage(facts_path, "export_filename_open")
        filename = "session-sid-pty-export.md"
        terminal.wait_for_screen_text(filename)
        deadline = time.monotonic() + 2.0
        while True:
            snapshot = terminal.screen.snapshot()
            filename_row = next(
                index
                for index, line in enumerate(snapshot.visible_lines)
                if filename in line
            )
            filename_column = snapshot.visible_lines[filename_row].index(filename)
            if (
                not snapshot.cursor.hidden
                and snapshot.cursor.row == filename_row
                and snapshot.cursor.column == filename_column + len(filename)
            ):
                break
            if time.monotonic() >= deadline:
                raise AssertionError(
                    "export filename cursor did not settle at the edit point: "
                    f"{snapshot.cursor!r}"
                )
            time.sleep(0.01)

        assert not snapshot.cursor.hidden
        assert snapshot.cursor.row == filename_row
        assert snapshot.cursor.column == filename_column + len(filename)
        assert "Press enter to confirm or esc to go back" in snapshot.visible_text
        assert (
            terminal.screen.cell(filename_row, 0).foreground
            != terminal.screen.cell(filename_row, filename_column).foreground
        )

        terminal.send_key(PtyKey.HOME)
        terminal.write_user_text("custom-")
        terminal.send_key(PtyKey.ENTER)
        consumed = _wait_for_stage(facts_path, "export_filename_consumed")
        facts_path.with_suffix(".ack").write_text(
            "export-observed",
            encoding="ascii",
        )

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(consumed)
    assert details["export_filename_result"] == f"custom-{filename}"
    assert details["draft_after_export"] == ""
    assert facts["stage"] == "complete"
    assert _submissions(facts) == []


def test_transcript_pager_navigation_preserves_composer(tmp_path: Path) -> None:
    """验证真实 PTY 的 Home/PageDown/Shift+Space/q 仅操作记录页。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_tui("transcript_pager", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "transcript_pager")
        terminal.write_user_text("draft remains")
        _wait_for_stage(facts_path, "transcript_input_ready")
        terminal.send_key(PtyKey.CTRL_T)
        _wait_for_stage(facts_path, "transcript_scroll_open")
        terminal.send_key(PtyKey.HOME)
        _wait_for_stage(facts_path, "transcript_at_top")
        terminal.send_key(PtyKey.PAGE_DOWN)
        _wait_for_stage(facts_path, "transcript_paged_down")
        terminal.send_key(PtyKey.SHIFT_SPACE)
        _wait_for_stage(facts_path, "transcript_paged_up")
        terminal.write_user_text("q")
        _wait_for_stage(facts_path, "transcript_pager_consumed")
        facts_path.with_suffix(".ack").write_text("transcript-observed", encoding="ascii")

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    assert details["transcript_initial_offset"] > 0
    assert details["transcript_paged_offset"] > 0
    assert details["transcript_page_up_offset"] < details["transcript_paged_offset"]
    assert details["draft_after_transcript"] == "draft remains"
    assert _submissions(facts) == []


def test_bracketed_paste_preserves_multiline_unicode(tmp_path: Path) -> None:
    """验证真实 Bracketed Paste 不把多行、宽字符和组合字符拆成快捷键。"""
    facts_path = tmp_path / "facts.json"
    pasted = "first\r\nsecond宽🙂e\u0301\n" + ("x" * 8192)
    expected = pasted.replace("\r\n", "\n").strip()
    with _spawn_tui("bracketed_paste", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "bracketed_paste")
        terminal.write_user(
            b"\x1b[200~" + pasted.encode("utf-8") + b"\x1b[201~"
        )
        terminal.wait_for_screen_text("[Pasted Content")
        terminal.send_key(PtyKey.ENTER)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    submissions = _submissions(facts)
    assert len(submissions) == 1
    assert submissions[0]["value"] == expected
    assert submissions[0]["paste_values"] == [pasted.replace("\r\n", "\n")]


def test_focus_events_adjacent_to_input_do_not_consume_keys(tmp_path: Path) -> None:
    """验证 focus gained/lost 与输入相邻时用户文本仍只交付一次。"""
    facts_path = tmp_path / "facts.json"
    value = "focus-safe-🙂"
    with _spawn_tui("focus_adjacent", facts_path) as terminal:
        _wait_for_tui_ready(terminal, "focus_adjacent")
        terminal.write_user(b"\x1b[I" + value.encode("utf-8") + b"\x1b[O")
        terminal.wait_for_screen_text("focus-safe-")
        terminal.send_key(PtyKey.ENTER)

        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    assert [item["value"] for item in _submissions(facts)] == [value]


# 初始实测最慢约 235ms；保留 CI 主机调度余量，不作为产品 SLA。
_STREAM_INPUT_GATE_MS = 1000.0


@pytest.mark.parametrize("columns", (40, 100))
@pytest.mark.parametrize("sample", range(1, 4))
def test_stream_input_visible_during_sustained_output(
    tmp_path: Path, columns: int, sample: int, record_property,
) -> None:
    """按键至 PTY 可见文本的端到端测量，不把渲染请求当作真实 FPS。"""
    facts_path = tmp_path / "facts.json"
    draft = "stream-input-probe"
    with _spawn_tui(
        "stream_input_latency", facts_path,
        size=TerminalSize(rows=24, columns=columns),
    ) as terminal:
        _wait_for_tui_ready(terminal, "stream_input_latency")
        _wait_for_stage(facts_path, "streaming")
        terminal.wait_for_screen_text("stream chunk", timeout=5.0)
        started = time.perf_counter()
        terminal.write_user_text(draft)
        terminal.wait_for_screen_text(draft, timeout=2.0)
        latency_ms = (time.perf_counter() - started) * 1000
        facts_path.with_suffix(".release").touch()
        assert terminal.wait_for_exit(timeout=10.0) == 0
        facts = _read_facts(facts_path)

    details = _details(facts)
    # 先保存测量证据，再判断门槛，避免慢样本失败时丢失统计。
    record_property("columns", columns)
    record_property("sample", sample)
    record_property("input_visible_ms", round(latency_ms, 3))
    for key, value in details.items():
        if isinstance(value, (int, float)):
            record_property(key, value)
    print(json.dumps({
        "columns": columns, "sample": sample,
        "input_visible_ms": latency_ms, **details,
    }, ensure_ascii=False))
    assert details["draft"] == draft
    assert details["stream_chunks"] >= 30
    assert details["render_revisions"] > 0
    assert details["activity_ticks"] > 0
    assert details["activity_skipped"] >= 0
    assert details["activity_max_lateness_ms"] >= 0
    assert details["activity_max_composition_ms"] >= 0
    assert 0 <= details["activity_frames_unchanged"] <= details["activity_frame_requests"]
    assert latency_ms <= _STREAM_INPUT_GATE_MS
