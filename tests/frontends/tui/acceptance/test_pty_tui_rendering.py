import json
import os
import sys
import time
from pathlib import Path

import pytest

from agent.protocol.json_value import ThawedJsonValue
from agent.protocol.json_value import freeze_json
from agent.protocol.json_value import thaw_object
from frontends.tui.features.permissions import PERMISSION_OPTIONS
from tests.pty import PtyKey
from tests.pty import TerminalHarness
from tests.pty import TerminalInputSource
from tests.pty import TerminalMode
from tests.pty import TerminalSize
from tests.pty import TerminalSnapshot
from tests.pty import spawn_terminal


pytestmark = pytest.mark.pty_acceptance


def _spawn_render_scenario(
    scenario: str,
    facts_path: Path,
    *,
    size: TerminalSize = TerminalSize(rows=24, columns=80),
) -> TerminalHarness:
    """在原生 PTY 中启动真实产品渲染场景。"""
    return spawn_terminal(
        [
            sys.executable,
            "-m",
            "tests.pty.tui_render_scenario",
            scenario,
            str(facts_path),
        ],
        cwd=Path.cwd(),
        env=os.environ,
        size=size,
        failure_artifact_directory=facts_path.parent / "artifacts",
    )


def test_permissions_descriptions_wrap_and_scroll_in_real_tty(tmp_path: Path) -> None:
    facts_path = tmp_path / "facts.json"
    frames = []
    with _spawn_render_scenario(
        "permissions_wrap", facts_path, size=TerminalSize(rows=30, columns=120),
    ) as terminal:
        for stage, next_size in (
            ("permissions_wide", TerminalSize(rows=30, columns=80)),
            ("permissions_medium", TerminalSize(rows=18, columns=40)),
        ):
            facts = _wait_for_stage(facts_path, stage)
            snapshot = terminal.wait_for_screen_text("Exercise caution when using.")
            text = "".join(snapshot.visible_text.split())
            for value, _label, description in PERMISSION_OPTIONS:
                if value != "read-only" or sys.platform == "win32":
                    assert "".join(description.split()) in text
            assert _detail(facts, "tty") == {"stdin": True, "stdout": True}
            assert "…" not in snapshot.visible_text
            frames.append(f"[{stage}]\n{snapshot.visible_text}")
            terminal.resize(next_size)
            _acknowledge(facts_path, stage)
        _wait_for_stage(facts_path, "permissions_narrow")
        snapshot = terminal.wait_for_screen_text("Full Access")
        assert "Update Model Permissions" in snapshot.visible_text
        frames.append(f"[permissions_narrow]\n{snapshot.visible_text}")
        terminal.write_user(b"\x1b[A")
        _acknowledge(facts_path, "permissions_narrow")
        _wait_for_stage(facts_path, "permissions_selected")
        snapshot = terminal.wait_for_screen_text("unsafe.")
        assert "Onlyaskforactionsdetectedaspotentiallyunsafe." in "".join(snapshot.visible_text.split())
        frames.append(f"[permissions_selected]\n{snapshot.visible_text}")
        terminal.save_failure_artifacts(tmp_path / "permissions-recording")
        terminal.send_key(PtyKey.ESCAPE)
        _acknowledge(facts_path, "permissions_selected")
        assert terminal.wait_for_exit(timeout=10) == 0
    (tmp_path / "permissions-frames.txt").write_text("\n\n".join(frames), encoding="utf-8")


def test_slash_completion_wraps_and_keeps_selected_description_visible_in_real_tty(tmp_path: Path) -> None:
    facts_path = tmp_path / "facts.json"
    frames = []
    with _spawn_render_scenario("slash_wrap", facts_path) as terminal:
        _wait_for_stage(facts_path, "slash_ready")
        terminal.write_user_text("/m")
        _acknowledge(facts_path, "slash_ready")
        facts = _wait_for_stage(facts_path, "slash_wide")
        snapshot = terminal.wait_for_screen_text("manages all services")
        frames.append(f"[slash_wide]\n{snapshot.visible_text}")
        # 三行候选区只容得下完整的 /mcp 描述，确保确实经过滚动。
        terminal.resize(TerminalSize(rows=7, columns=32))
        _acknowledge(facts_path, "slash_wide")
        _wait_for_stage(facts_path, "slash_narrow")
        mcp_steps = _detail(facts, "mcp_steps")
        assert isinstance(mcp_steps, int)
        terminal.write_user(b"\x1b[B" * mcp_steps)
        _acknowledge(facts_path, "slash_narrow")
        _wait_for_stage(facts_path, "slash_selected")
        snapshot = terminal.wait_for_screen_text("services")
        text = "".join(snapshot.visible_text.split())
        assert "SelectoneMCPservice;/mcp<action>managesallservices" in text
        assert "…" not in snapshot.visible_text
        assert "/model" not in snapshot.visible_text
        frames.append(f"[slash_selected]\n{snapshot.visible_text}")
        terminal.resize(TerminalSize(rows=24, columns=80))
        _acknowledge(facts_path, "slash_selected")
        _wait_for_stage(facts_path, "slash_expanded")
        snapshot = terminal.wait_for_screen_text("manages all services")
        assert "/model" in snapshot.visible_text
        frames.append(f"[slash_expanded]\n{snapshot.visible_text}")
        terminal.send_key(PtyKey.ESCAPE)
        _acknowledge(facts_path, "slash_expanded")
        _wait_for_stage(facts_path, "slash_closed")
        terminal.wait_for_screen_text("pty-model")
        snapshot = terminal.screen.snapshot()
        assert "/m" in snapshot.visible_text
        assert "Select one MCP" not in snapshot.visible_text
        frames.append(f"[slash_closed]\n{snapshot.visible_text}")
        terminal.save_failure_artifacts(tmp_path / "slash-recording")
        _acknowledge(facts_path, "slash_closed")
        assert terminal.wait_for_exit(timeout=10) == 0
    (tmp_path / "slash-frames.txt").write_text("\n\n".join(frames), encoding="utf-8")


@pytest.mark.parametrize("scenario,columns", [("computer", 100), ("computer", 60), ("computer_static", 80)])
def test_computer_activity_animation_and_terminal_handoff(tmp_path: Path, scenario: str, columns: int) -> None:
    facts_path = tmp_path / "facts.json"
    frames = []
    with _spawn_render_scenario(scenario, facts_path, size=TerminalSize(rows=30, columns=columns)) as terminal:
        for stage, expected in (
            ("computer_one_running", "Inspecting window"),
            ("computer_approval", "Inspecting window"),
            ("computer_one_completed", "Captured screenshot"),
            ("computer_two_running", "Clicking"),
            ("computer_two_completed", "stale_observation"),
            ("computer_group_completed", "Used computer · 2 actions"),
            ("computer_interrupt_ready", "Typing text"),
        ):
            _wait_for_stage(facts_path, stage)
            snapshot = terminal.wait_for_screen_text(expected)
            text = snapshot.visible_text
            assert "private-window-reference" not in text and "HIDDEN INPUT" not in text
            if stage not in {"computer_group_completed", "computer_interrupt_ready"}:
                assert text.count("Using computer") == 1 and "Used computer" not in text
            row = next(i for i, line in enumerate(snapshot.visible_lines) if "Using computer" in line or "Used computer" in line)
            line = snapshot.visible_lines[row]
            column = line.index("computer")
            title_cell = terminal.screen.cell(row, column)
            samples = []
            dot_styles = []
            dot_column = line.index("•")
            for _ in range(28 if stage in {"computer_one_running", "computer_two_running"} else 6):
                time.sleep(0.055)
                current = terminal.screen.snapshot()
                samples.append(current.visible_lines[row])
                dot = terminal.screen.cell(row, dot_column)
                dot_styles.append((dot.foreground, dot.background, dot.bold))
                assert terminal.screen.cell(row, column).foreground == title_cell.foreground
                assert terminal.screen.cell(row, column).background == title_cell.background
            assert len(set(samples)) == 1
            if stage in {"computer_one_running", "computer_two_running"}:
                if scenario == "computer":
                    assert len(set(dot_styles)) >= 8
                    assert {bold for _fg, _bg, bold in dot_styles} == {False}
                else:
                    assert len(set(dot_styles)) == 1
            if stage == "computer_approval":
                assert len(set(dot_styles)) == 1
                assert "• Using computer" in samples[-1]
            assert "Thinking" not in terminal.screen.snapshot().visible_text
            frames.append(f"[{stage}]\n{terminal.screen.snapshot().visible_text}")
            _acknowledge(facts_path, stage)
        terminal.send_key(PtyKey.CTRL_C)
        facts = _wait_for_stage(facts_path, "computer_interrupted")
        interrupted = terminal.wait_for_screen_text("1 interrupted")
        assert "Using computer" not in interrupted.visible_text
        assert "Thinking" not in interrupted.visible_text
        assert "1 failed" in _screen_archive(interrupted)
        assert _detail(facts, "tty") == {"stdin": True, "stdout": True}
        frames.append(f"[computer_interrupted]\n{interrupted.visible_text}")
        (tmp_path / "computer-frames.txt").write_text("\n\n".join(frames), encoding="utf-8")
        terminal.save_failure_artifacts(tmp_path / "terminal-recording")
        _acknowledge(facts_path, "computer_interrupted")
        assert terminal.wait_for_exit(timeout=10) == 0


@pytest.mark.parametrize("scenario,columns", [("tool_calls", 100), ("tool_calls", 60), ("tool_calls_static", 80)])
def test_tool_calls_update_in_place_and_handoff_without_title_flash(tmp_path: Path, scenario: str, columns: int) -> None:
    facts_path = tmp_path / "facts.json"
    frames = []
    title_colors = None
    with _spawn_render_scenario(scenario, facts_path, size=TerminalSize(rows=38, columns=columns)) as terminal:
        for stage, expected in (
            ("tool_one_running", "Calling remote_tool"),
            ("tool_approval", "Calling remote_tool"),
            ("tool_one_completed", "Completed (no text output)"),
            ("tool_model_wait", "Thinking"),
            ("tool_body", "TOOL result explained"),
            ("tool_two_running", "query='two'"),
            ("tool_two_completed", "Service unavailable"),
            ("tool_three_running", "query='three'"),
            ("tool_three_completed", "Cancelled by user"),
            ("tool_interrupt_ready", "query='four'"),
        ):
            _wait_for_stage(facts_path, stage)
            snapshot = terminal.wait_for_screen_text(expected)
            running = stage.endswith("running") or stage in {"tool_approval", "tool_interrupt_ready"}
            label = "Calling remote_tool" if running else "Called remote_tool"
            row = next(i for i in reversed(range(len(snapshot.visible_lines))) if label in snapshot.visible_lines[i])
            column = snapshot.visible_lines[row].index("remote_tool")
            cell = terminal.screen.cell(row, column)
            colors = (cell.foreground, cell.background)
            if title_colors is None:
                title_colors = colors
            assert colors == title_colors
            samples = []
            dot_styles = []
            dot_column = snapshot.visible_lines[row].index("•")
            for _ in range(28 if running and stage != "tool_approval" else 6):
                time.sleep(0.055)
                current = terminal.screen.snapshot()
                samples.append(current.visible_lines[row])
                dot = terminal.screen.cell(row, dot_column)
                dot_styles.append((dot.foreground, dot.background, dot.bold))
                cell = terminal.screen.cell(row, column)
                assert (cell.foreground, cell.background) == title_colors
            assert len(set(samples)) == 1
            if running and stage != "tool_approval" and scenario == "tool_calls":
                assert len(set(dot_styles)) >= 8
                assert {bold for _fg, _bg, bold in dot_styles} == {False}
            else:
                assert len(set(dot_styles)) == 1
            current = terminal.screen.snapshot()
            if stage != "tool_model_wait":
                assert "Thinking" not in current.visible_text
            if stage.endswith("completed"):
                assert "Calling remote_tool" not in current.visible_text
            assert current.visible_text.count("Calling remote_tool") <= 1
            frames.append(f"[{stage}]\n{current.visible_text}")
            _acknowledge(facts_path, stage)
        terminal.send_key(PtyKey.CTRL_C)
        facts = _wait_for_stage(facts_path, "tool_interrupted")
        snapshot = terminal.wait_for_screen_text("Interrupted remote_tool")
        assert "Result unconfirmed" in snapshot.visible_text
        assert "Calling remote_tool" not in snapshot.visible_text
        assert "Thinking" not in snapshot.visible_text
        assert _screen_archive(snapshot).count("Called remote_tool") == 3
        assert _detail(facts, "tty") == {"stdin": True, "stdout": True}
        frames.append(f"[tool_interrupted]\n{snapshot.visible_text}")
        (tmp_path / "tool-call-frames.txt").write_text("\n\n".join(frames), encoding="utf-8")
        terminal.save_failure_artifacts(tmp_path / "terminal-recording")
        _acknowledge(facts_path, "tool_interrupted")
        assert terminal.wait_for_exit(timeout=10) == 0


@pytest.mark.parametrize("columns", [60, 100])
def test_continuous_handoffs_keep_one_animation_owner_in_real_tty(tmp_path: Path, columns: int) -> None:
    facts_path = tmp_path / "facts.json"
    snapshots = []
    title_style = None
    with _spawn_render_scenario("handoffs", facts_path, size=TerminalSize(rows=38, columns=columns)) as terminal:
        for stage, expected in (
            ("handoff_tool", "query='one'"),
            ("handoff_late_computer", "Captured screenshot"),
            ("handoff_retry", "Retrying"),
            ("handoff_approval", "Calling remote_tool"),
            ("handoff_retry_restored", "Retrying"),
            ("handoff_resumed", "Calling remote_tool"),
            ("handoff_same_name", "Calling remote_tool"),
            ("handoff_resize", "query='two'"),
            ("handoff_computer_start", "Using computer"),
            ("handoff_late_generic", "BACKFILLED RESULT"),
            ("handoff_reviewing", "reviewing result"),
            ("handoff_body", "HANDOFF body after tools"),
            ("handoff_cancel_paused", "query='cancel'"),
            ("handoff_cancel_ready", "query='cancel'"),
            ("handoff_terminal", "Interrupted remote_tool"),
        ):
            _wait_for_stage(facts_path, stage)
            terminal.wait_for_screen_text(expected)
            if stage in {"handoff_tool", "handoff_resize"}:
                for width in (40, 110, columns):
                    size = TerminalSize(rows=38, columns=width)
                    terminal.resize(size)
                    deadline = time.monotonic() + 2.0
                    expected_geometry = [_expected_tui_width(size), size.rows]
                    while time.monotonic() < deadline:
                        facts = _wait_for_stage(facts_path, stage, timeout=deadline - time.monotonic())
                        if _detail(facts, "settled_geometry") == expected_geometry:
                            break
                        time.sleep(0.01)
                    else:
                        raise AssertionError(f"handoff resize did not settle at {width} columns")
                    terminal.wait_for_screen_text(expected)
            samples = []
            dot_styles = []
            breathing = stage in {"handoff_tool", "handoff_resumed", "handoff_same_name", "handoff_resize", "handoff_reviewing", "handoff_cancel_ready", "handoff_late_computer", "handoff_late_generic"}
            for _ in range(36 if breathing else 6):
                time.sleep(0.055)
                snapshot = terminal.screen.snapshot()
                samples.append(snapshot.visible_text)
                for row, line in enumerate(snapshot.visible_lines):
                    if "• Calling" in line or "• Using computer" in line:
                        dot = terminal.screen.cell(row, line.index("•"))
                        dot_styles.append((dot.foreground, dot.background, dot.bold))
                assert "Thinking" not in snapshot.visible_text
                title_rows = [i for i, line in enumerate(snapshot.visible_lines) if "remote_tool" in line]
                for row in title_rows:
                    column = snapshot.visible_lines[row].index("remote_tool")
                    cell = terminal.screen.cell(row, column)
                    style = (cell.foreground, cell.background, cell.bold)
                    if title_style is None:
                        title_style = style
                    assert style == title_style
                if stage in {"handoff_retry", "handoff_approval", "handoff_retry_restored", "handoff_cancel_paused"}:
                    assert "• Calling remote_tool" in snapshot.visible_text
                if stage in {"handoff_approval", "handoff_cancel_paused"}:
                    assert "Retrying" not in snapshot.visible_text
                if stage == "handoff_same_name":
                    assert "Called remote_tool" in snapshot.visible_text
                    assert snapshot.visible_text.count("Calling remote_tool") == 1
                if stage == "handoff_late_computer":
                    assert "1 unconfirmed" not in snapshot.visible_text
                    assert snapshot.visible_text.count("Used computer") == 1
                    assert "Calling remote_tool" in snapshot.visible_text
                if stage == "handoff_late_generic":
                    assert snapshot.visible_text.count("Using computer") == 1
                    assert "Calling remote_tool" not in snapshot.visible_text
                if stage == "handoff_terminal":
                    assert all(label not in snapshot.visible_text for label in ("Calling", "Using computer", "LATE RESULT"))
            if breathing:
                if len(set(samples)) != 1:
                    (tmp_path / "unstable-frames.txt").write_text(
                        f"[{stage}]\n" + "\n[frame]\n".join(dict.fromkeys(samples)),
                        encoding="utf-8",
                    )
                assert len(set(samples)) == 1, stage
                assert len(set(dot_styles)) >= 8
                assert {bold for _fg, _bg, bold in dot_styles} == {False}
            if stage in {"handoff_approval", "handoff_cancel_paused", "handoff_terminal"}:
                assert len(set(samples)) == 1
                assert len(set(dot_styles)) <= 1
            snapshots.append(f"[{stage}]\n{samples[-1]}")
            _acknowledge(facts_path, stage)
            if stage == "handoff_cancel_ready":
                terminal.send_key(PtyKey.CTRL_C)
        assert terminal.wait_for_exit(timeout=10) == 0
        facts = _read_facts(facts_path)
        assert _detail(facts, "tty") == {"stdin": True, "stdout": True}
        frames = _detail(facts, "frames")
        assert isinstance(frames, list) and len(frames) > 30
        for frame in frames:
            assert isinstance(frame, dict)
            text = frame["text"]
            assert isinstance(text, str)
            assert "Thinking" not in text
            if frame["stage"] == "handoff_terminal":
                assert all(label not in text for label in ("Calling", "Using computer", "Retrying", "LATE RESULT"))
        (tmp_path / "handoff-frames.txt").write_text("\n\n".join(snapshots), encoding="utf-8")
        terminal.save_failure_artifacts(tmp_path / "terminal-recording")


def test_background_process_finishes_on_screen_without_model_polling(tmp_path: Path) -> None:
    facts_path = tmp_path / "facts.json"
    with _spawn_render_scenario("process_completion", facts_path) as terminal:
        _wait_for_stage(facts_path, "process_running")
        terminal.wait_for_screen_text("1 background terminal running", timeout=5)
        assert "Ran PTY background command" not in _screen_archive(terminal.screen.snapshot())
        _acknowledge(facts_path, "process_running")
        facts = _wait_for_stage(facts_path, "process_completed")
        terminal.wait_for_screen_text("PTY OUTPUT last", timeout=5)
        screen = _screen_archive(terminal.screen.snapshot())
        assert screen.count("Ran PTY background command") == 1
        assert "PTY OUTPUT first" in screen
        assert "1 background terminal running" not in terminal.screen.snapshot().visible_text
        document = _detail(facts, "document_text")
        assert isinstance(document, str)
        assert document.count("Ran PTY background command") == 1
        _acknowledge(facts_path, "process_completed")
        assert terminal.wait_for_exit(timeout=10) == 0


def _read_facts(path: Path) -> dict[str, ThawedJsonValue]:
    """读取并验证子进程发布的渲染事实。"""
    loaded = json.loads(path.read_text(encoding="utf-8"))
    return thaw_object(
        freeze_json(loaded, field_name="PTY render facts"),
        field_name="PTY render facts",
    )


def _wait_for_stage(
    path: Path,
    expected: str,
    *,
    timeout: float = 10.0,
) -> dict[str, ThawedJsonValue]:
    """等待子进程原子发布指定渲染阶段。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            try:
                facts = _read_facts(path)
            except (OSError, json.JSONDecodeError):
                facts = None
            if facts is not None and facts.get("stage") == expected:
                return facts
        time.sleep(0.01)
    raise TimeoutError(f"timed out waiting for PTY render stage {expected!r}")


def _acknowledge(path: Path, stage: str) -> None:
    """允许子进程在父进程完成当前 Screen 断言后继续。"""
    path.with_suffix(f".{stage}.ack").write_text("observed", encoding="ascii")


def _screen_archive(snapshot: TerminalSnapshot) -> str:
    """返回原生 scrollback 与可见 Screen 的单一有序文本。"""
    return "\n".join((snapshot.scrollback_text, snapshot.visible_text))


def _detail(
    facts: dict[str, ThawedJsonValue],
    name: str,
) -> ThawedJsonValue:
    """返回一个存在的具名渲染事实。"""
    details = facts.get("details")
    if not isinstance(details, dict) or name not in details:
        raise KeyError(f"PTY render fact is missing: {name}")
    return details[name]


def _assert_balanced_mode(
    modes: tuple[TerminalMode, ...],
    enabled: TerminalMode,
    disabled: TerminalMode,
    *,
    required: bool = True,
) -> None:
    """断言终端 mode 的启停数量与最终状态均已收敛。"""
    enabled_count = modes.count(enabled)
    disabled_count = modes.count(disabled)
    if required:
        assert enabled_count > 0
    assert enabled_count == disabled_count
    if enabled_count:
        assert max(index for index, mode in enumerate(modes) if mode is disabled) > max(
            index for index, mode in enumerate(modes) if mode is enabled
        )


def _assert_cursor_restored(modes: tuple[TerminalMode, ...]) -> None:
    """断言渲染期间隐藏过的光标最终重新可见。"""
    assert TerminalMode.CURSOR_HIDDEN in modes
    assert TerminalMode.CURSOR_SHOWN in modes
    assert max(
        index for index, mode in enumerate(modes)
        if mode is TerminalMode.CURSOR_SHOWN
    ) > max(
        index for index, mode in enumerate(modes)
        if mode is TerminalMode.CURSOR_HIDDEN
    )


def _assert_first_frame_golden(
    snapshot: TerminalSnapshot,
    size: TerminalSize,
) -> None:
    """核对各平台共享的首帧结构 golden。"""
    assert len(snapshot.visible_lines) == size.rows
    assert all(len(line) == size.columns for line in snapshot.visible_lines)
    nonblank = [line.rstrip() for line in snapshot.visible_lines if line.strip()]
    assert any("›" in line for line in nonblank)
    assert any("pty-model" in line for line in nonblank)
    assert any("test" in line for line in nonblank)
    assert 0 <= snapshot.cursor.row < size.rows
    assert 0 <= snapshot.cursor.column < size.columns
    assert not snapshot.cursor.hidden


def _expected_tui_width(size: TerminalSize) -> int:
    """返回 prompt_toolkit 在当前平台暴露的内容宽度。"""
    return size.columns - 1 if sys.platform == "win32" else size.columns


def test_idle_resize_without_keys_after_open_and_reopen(tmp_path: Path) -> None:
    facts_path = tmp_path / "facts.json"
    with _spawn_render_scenario("idle_resize", facts_path) as terminal:
        for stage, size in (
            ("initial", TerminalSize(rows=18, columns=44)),
            ("reopened", TerminalSize(rows=28, columns=100)),
        ):
            facts = _wait_for_stage(facts_path, f"{stage}_ready")
            assert _detail(facts, "tty") == {"stdin": True, "stdout": True}
            terminal.resize(size)
            _acknowledge(facts_path, f"{stage}_ready")
            facts = _wait_for_stage(facts_path, f"{stage}_resized")
            assert _detail(facts, f"{stage}_geometry") == [_expected_tui_width(size), size.rows]
            terminal.wait_for_screen_text("pty-model")
            _assert_first_frame_golden(terminal.screen.snapshot(), size)
            assert not any(event.source is TerminalInputSource.USER for event in terminal.input_events)
            terminal.save_failure_artifacts(tmp_path / stage)
            _acknowledge(facts_path, f"{stage}_resized")
        assert terminal.wait_for_exit(timeout=10) == 0
        facts = _read_facts(facts_path)
        assert facts["stage"] == "complete" and facts["submissions"] == []
        assert _detail(facts, "application_running") is False
        assert _detail(facts, "application_background_tasks") == 0
        _assert_cursor_restored(tuple(event.mode for event in terminal.mode_events))


@pytest.mark.parametrize(
    "size",
    (
        TerminalSize(rows=24, columns=80),
        TerminalSize(rows=32, columns=120),
        TerminalSize(rows=12, columns=40),
        TerminalSize(rows=8, columns=80),
    ),
    ids=("80x24", "120x32", "narrow", "short"),
)
def test_startup_frame_matches_shared_screen_golden(
    tmp_path: Path,
    size: TerminalSize,
) -> None:
    """验证常规、窄屏和短屏启动首帧无空白、越界或隐藏光标。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_render_scenario("first_frame", facts_path, size=size) as terminal:
        facts = _wait_for_stage(facts_path, "first_frame")
        snapshot = terminal.wait_for_screen_text("›")
        _assert_first_frame_golden(snapshot, size)
        assert _detail(facts, "terminal_width") == _expected_tui_width(size)
        assert _detail(facts, "terminal_height") == size.rows
        terminal.session.wait_for_output("\x1b]0;pty-workspace\x07")
        _acknowledge(facts_path, "first_frame")
        assert terminal.wait_for_exit(timeout=10.0) == 0

        raw = terminal.diagnostics().raw_output
        modes = tuple(event.mode for event in terminal.mode_events)

    assert b"\x1b]0;pty-workspace\x07" in raw
    assert raw.rfind(b"\x1b]0;\x07") > raw.find(b"\x1b]0;pty-workspace\x07")
    _assert_balanced_mode(
        modes,
        TerminalMode.BRACKETED_PASTE_ENABLED,
        TerminalMode.BRACKETED_PASTE_DISABLED,
    )
    _assert_cursor_restored(modes)
    assert modes[-1] in {
        TerminalMode.CURSOR_SHOWN,
        TerminalMode.BRACKETED_PASTE_DISABLED,
        TerminalMode.FOCUS_REPORTING_DISABLED,
        TerminalMode.KEYBOARD_ENHANCEMENT_RESTORED,
    }


def test_dynamic_layout_regions_do_not_overlap(tmp_path: Path) -> None:
    """验证正文、状态、队列和多行输入在真实 Screen 中保持独立区域。"""
    facts_path = tmp_path / "facts.json"
    size = TerminalSize(rows=18, columns=72)
    with _spawn_render_scenario("layout", facts_path, size=size) as terminal:
        facts = _wait_for_stage(facts_path, "layout")
        for marker in (
            "LAYOUT TRANSCRIPT",
            "LAYOUT STATUS",
            "LAYOUT QUEUED",
            "LAYOUT PENDING",
            "LAYOUT DRAFT",
        ):
            terminal.wait_for_screen_text(marker)
        snapshot = terminal.screen.snapshot()
        archive = _screen_archive(snapshot)
        assert archive.count("LAYOUT TRANSCRIPT") == 1
        assert archive.count("LAYOUT STATUS") == 1
        assert archive.count("LAYOUT QUEUED") == 1
        assert archive.count("LAYOUT PENDING") == 1
        assert archive.count("LAYOUT DRAFT") == 1
        assert _detail(facts, "queued_active") is True
        assert _detail(facts, "pending_active") is True
        assert 0 <= snapshot.cursor.row < size.rows
        assert 0 <= snapshot.cursor.column < size.columns
        _acknowledge(facts_path, "layout")
        assert terminal.wait_for_exit(timeout=10.0) == 0


def test_stream_retry_keeps_attempt_order_and_exactly_once_final_text(
    tmp_path: Path,
) -> None:
    """验证 delta、provider supersede 和最终正文不产生空白或重复块。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_render_scenario("stream_retry", facts_path) as terminal:
        _wait_for_stage(facts_path, "old_attempt")
        old = terminal.wait_for_screen_text("STREAM OLD attempt")
        assert _screen_archive(old).count("STREAM OLD attempt") == 1
        _acknowledge(facts_path, "old_attempt")

        settled_facts = _wait_for_stage(facts_path, "stream_settled")
        settled = terminal.wait_for_screen_text("STREAM LONGWORD")
        settled_archive = _screen_archive(settled)
        assert "STREAM OLD width marker" in settled_archive
        assert "宽" in settled_archive
        assert "🙂" in settled_archive
        document_text = _detail(settled_facts, "document_text")
        assert isinstance(document_text, str)
        assert "STREAM OLD width marker 宽🙂é" in document_text
        assert _detail(settled_facts, "scrollback_lines") > 0
        _acknowledge(facts_path, "stream_settled")

        _wait_for_stage(facts_path, "retrying")
        retrying = terminal.wait_for_screen_text("Retrying")
        retry_archive = _screen_archive(retrying)
        assert retry_archive.index("STREAM OLD attempt") < retry_archive.index(
            "Previous attempt interrupted; retrying"
        )
        assert retry_archive.strip()
        _acknowledge(facts_path, "retrying")

        _wait_for_stage(facts_path, "new_attempt")
        regenerated = terminal.wait_for_screen_text("STREAM NEW regenerated")
        regenerated_archive = _screen_archive(regenerated)
        assert regenerated_archive.index("Previous attempt") < regenerated_archive.index(
            "STREAM NEW regenerated"
        )
        _acknowledge(facts_path, "new_attempt")

        facts = _wait_for_stage(facts_path, "stream_final")
        final_snapshot = terminal.wait_for_screen_text("STREAM NEW regenerated")
        assert _detail(facts, "old_count") == 1
        assert _detail(facts, "retry_count") == 1
        assert _detail(facts, "new_count") == 1
        final_archive = _screen_archive(final_snapshot)
        assert final_archive.count("STREAM OLD attempt") == 1
        assert final_archive.count("STREAM NEW regenerated") == 1
        final_document = _detail(facts, "document_text")
        assert isinstance(final_document, str)
        assert final_document.count("STREAM USER request") == 1
        _acknowledge(facts_path, "stream_final")
        assert terminal.wait_for_exit(timeout=10.0) == 0
        modes = tuple(event.mode for event in terminal.mode_events)

    _assert_balanced_mode(
        modes,
        TerminalMode.SYNCHRONIZED_OUTPUT_ENABLED,
        TerminalMode.SYNCHRONIZED_OUTPUT_DISABLED,
    )
    _assert_cursor_restored(modes)


def test_tool_approval_effect_and_shell_states_converge_in_place(
    tmp_path: Path,
) -> None:
    """验证活动状态消失后只保留一份工具、审批、effect 和 shell 终态。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_render_scenario("operations", facts_path) as terminal:
        _wait_for_stage(facts_path, "tool_active")
        terminal.wait_for_screen_text("Thinking")
        _acknowledge(facts_path, "tool_active")

        _wait_for_stage(facts_path, "approval_settled")
        terminal.wait_for_screen_text("echo PTY SHELL")
        _acknowledge(facts_path, "approval_settled")

        _wait_for_stage(facts_path, "shell_waiting")
        waiting = terminal.wait_for_screen_text("Waiting for background terminal")
        assert _screen_archive(waiting).count("Waiting for background terminal") == 1
        _acknowledge(facts_path, "shell_waiting")

        facts = _wait_for_stage(facts_path, "operations_final")
        final_snapshot = terminal.wait_for_screen_text("PTY EFFECT COMMITTED")
        archive = _screen_archive(final_snapshot)
        assert "Waiting for background terminal" not in final_snapshot.visible_text
        assert archive.count("PTY SHELL DONE") == 1
        assert archive.count("PTY EFFECT COMMITTED") == 1
        assert "Running echo PTY SHELL" not in final_snapshot.visible_text
        assert archive.count("Ran echo PTY SHELL") == 1
        assert _detail(facts, "shell_result_count") == 1
        assert _detail(facts, "effect_result_count") == 1
        block_kinds = _detail(facts, "block_kinds")
        assert isinstance(block_kinds, list)
        assert "approval" in block_kinds
        assert block_kinds.count("operation") == 2
        _acknowledge(facts_path, "operations_final")
        assert terminal.wait_for_exit(timeout=10.0) == 0
def test_resize_storm_reflows_stream_at_final_geometry(tmp_path: Path) -> None:
    """验证活动流在 resize storm 后只按最终尺寸重建且不丢 Unicode。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_render_scenario(
        "resize",
        facts_path,
        size=TerminalSize(rows=24, columns=100),
    ) as terminal:
        _wait_for_stage(facts_path, "resize_ready")
        terminal.wait_for_screen_text("RESIZE ROW 17")
        for size in (
            TerminalSize(rows=18, columns=78),
            TerminalSize(rows=10, columns=44),
            TerminalSize(rows=20, columns=90),
            TerminalSize(rows=14, columns=52),
        ):
            terminal.resize(size)
        _acknowledge(facts_path, "resize_ready")

        facts = _wait_for_stage(facts_path, "resize_final")
        snapshot = terminal.wait_for_screen_text("RESIZE ROW 17")
        final_size = TerminalSize(rows=14, columns=52)
        assert _detail(facts, "terminal_width") == _expected_tui_width(final_size)
        assert _detail(facts, "terminal_height") == 14
        assert _detail(facts, "row_zero_count") == 1
        assert _detail(facts, "row_last_count") == 1
        for row in range(final_size.rows):
            terminal.screen.cell(row, final_size.columns - 1)
        with pytest.raises(IndexError):
            terminal.screen.cell(0, final_size.columns)
        document_text = _detail(facts, "document_text")
        assert isinstance(document_text, str)
        assert "中文宽度🙂 é" in document_text
        continued_text = document_text.replace("\n  ", "")
        assert (
            "https://example.test/no-space/abcdefghijklmnopqrstuvwxyz0123456789"
            in continued_text
        )
        assert "sample.py" in document_text
        assert "new value with a longer rendered line" in document_text
        _acknowledge(facts_path, "resize_final")
        assert terminal.wait_for_exit(timeout=10.0) == 0
        modes = tuple(event.mode for event in terminal.mode_events)

    _assert_balanced_mode(
        modes,
        TerminalMode.SYNCHRONIZED_OUTPUT_ENABLED,
        TerminalMode.SYNCHRONIZED_OUTPUT_DISABLED,
    )


def test_input_menu_resize_clears_old_heading_and_preserves_submission(tmp_path: Path) -> None:
    facts_path = tmp_path / "facts.json"
    with _spawn_render_scenario("menu_resize", facts_path, size=TerminalSize(rows=28, columns=100)) as terminal:
        _wait_for_stage(facts_path, "menu_wide")
        terminal.wait_for_screen_text("RESIZE MENU FIELD")
        terminal.resize(TerminalSize(rows=22, columns=44))
        terminal.write_user_text("\x1b[D")
        _acknowledge(facts_path, "menu_wide")
        _wait_for_stage(facts_path, "menu_narrow")
        time.sleep(0.1)
        text = terminal.screen.snapshot().visible_text
        assert text.count("RESIZE MENU FIELD") == 1
        assert text.count("Type: string") == 1
        terminal.write_user_text("\r")
        _acknowledge(facts_path, "menu_narrow")
        _wait_for_stage(facts_path, "menu_done")
        time.sleep(0.1)
        assert "RESIZE MENU FIELD" not in terminal.screen.snapshot().visible_text
        _acknowledge(facts_path, "menu_done")
        assert terminal.wait_for_exit(timeout=10) == 0


def test_transcript_overlay_preserves_scroll_during_resize(
    tmp_path: Path,
) -> None:
    """验证 overlay 在活动输出与 resize 中保留滚动状态。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_render_scenario("overlay", facts_path) as terminal:
        _wait_for_stage(facts_path, "overlay_ready")
        terminal.write_user(b"\x14")
        _acknowledge(facts_path, "overlay_ready")

        _wait_for_stage(facts_path, "overlay_open")
        terminal.wait_for_screen_text("OVERLAY ROW 35")
        terminal.write_user(b"\x1b[5~")
        _acknowledge(facts_path, "overlay_open")

        live = _wait_for_stage(facts_path, "overlay_live")
        terminal.wait_for_screen_text("target-2")
        assert _detail(live, "live_offset") == _detail(live, "scrolled_offset")
        terminal.resize(TerminalSize(rows=16, columns=64))
        _acknowledge(facts_path, "overlay_live")

        resized = _wait_for_stage(facts_path, "overlay_resized")
        rich_snapshot = terminal.wait_for_screen_text("OVERLAY ROW 18")
        assert "target-2" in rich_snapshot.visible_text
        assert "OVERLAY LIVE target-2 update" not in rich_snapshot.visible_text
        final_size = TerminalSize(rows=16, columns=64)
        assert _detail(resized, "terminal_width") == _expected_tui_width(final_size)
        assert _detail(resized, "terminal_height") == 16
        assert _detail(resized, "resized_offset") == _detail(live, "live_offset")
        terminal.write_user(b"\x1b[F")
        terminal.wait_for_screen_text("OVERLAY LIVE target-2 update")
        terminal.write_user(b"\x14")
        _acknowledge(facts_path, "overlay_resized")
        assert terminal.wait_for_exit(timeout=10.0) == 0
        modes = tuple(event.mode for event in terminal.mode_events)

    _assert_balanced_mode(
        modes,
        TerminalMode.ALTERNATE_SCREEN_ENABLED,
        TerminalMode.ALTERNATE_SCREEN_DISABLED,
    )
    _assert_balanced_mode(
        modes,
        TerminalMode.ALTERNATE_SCROLL_ENABLED,
        TerminalMode.ALTERNATE_SCROLL_DISABLED,
    )
    _assert_balanced_mode(
        modes,
        TerminalMode.SYNCHRONIZED_OUTPUT_ENABLED,
        TerminalMode.SYNCHRONIZED_OUTPUT_DISABLED,
        required=False,
    )


@pytest.mark.parametrize(
    "scenario",
    ("sync_cancel", "sync_exception"),
    ids=("cancel", "exception"),
)
def test_terminal_modes_restore_after_render_failure(
    tmp_path: Path,
    scenario: str,
) -> None:
    """验证取消和异常退出均关闭同步输出并恢复光标与标题。"""
    facts_path = tmp_path / "facts.json"
    with _spawn_render_scenario(scenario, facts_path) as terminal:
        _wait_for_stage(facts_path, "sync_active")
        terminal.wait_for_modes((TerminalMode.SYNCHRONIZED_OUTPUT_ENABLED,))
        terminal.session.wait_for_output("\x1b]0;pty-workspace\x07")
        _acknowledge(facts_path, "sync_active")
        assert terminal.wait_for_exit(timeout=10.0) != 0
        diagnostics = terminal.diagnostics()
        modes = tuple(event.mode for event in terminal.mode_events)

    _assert_balanced_mode(
        modes,
        TerminalMode.SYNCHRONIZED_OUTPUT_ENABLED,
        TerminalMode.SYNCHRONIZED_OUTPUT_DISABLED,
    )
    _assert_cursor_restored(modes)
    assert not diagnostics.screen.cursor.hidden
    assert diagnostics.raw_output.rfind(b"\x1b]0;\x07") > diagnostics.raw_output.find(
        b"\x1b]0;pty-workspace\x07"
    )
