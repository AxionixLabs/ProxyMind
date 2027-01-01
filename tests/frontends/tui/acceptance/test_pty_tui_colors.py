import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

from agent.protocol.json_value import ThawedJsonValue
from agent.protocol.json_value import freeze_json
from agent.protocol.json_value import thaw_object
from metadata import const
from tests.pty import PtyKey
from tests.pty import TerminalEnvironment
from tests.pty import TerminalHarness
from tests.pty import TerminalMode
from tests.pty import TerminalSize
from tests.pty import TerminalSnapshot
from tests.pty import spawn_terminal


pytestmark = pytest.mark.pty_acceptance

_TERMINAL_SIZE = TerminalSize(rows=28, columns=100)
_TRUECOLOR_TERMINAL = TerminalEnvironment(
    term="xterm-256color",
    colorterm="truecolor",
)
_ANSI256_TERMINAL = TerminalEnvironment(
    term="xterm-256color",
    colorterm="",
)
_ANSI16_TERMINAL = TerminalEnvironment(
    term="xterm-color",
    colorterm="",
)
_NO_COLOR_TERMINAL = TerminalEnvironment(
    term="xterm-256color",
    colorterm="truecolor",
    no_color=True,
)
_CONCRETE_COLOR_SGR = re.compile(
    rb"\x1b\[[0-9;:]*(?:(?:3[0-7]|4[0-7]|9[0-7]|10[0-7])m|(?:38|48)[;:])"
)


def _spawn_color_scenario(
    scenario: str,
    theme: str,
    facts_path: Path,
    terminal: TerminalEnvironment,
    *,
    size: TerminalSize = _TERMINAL_SIZE,
) -> TerminalHarness:
    """在原生 PTY 中启动真实产品颜色场景。"""
    return spawn_terminal(
        [
            sys.executable,
            "-m",
            "tests.pty.tui_color_scenario",
            scenario,
            theme,
            str(facts_path),
        ],
        cwd=Path.cwd(),
        env=os.environ,
        size=size,
        terminal=terminal,
        failure_artifact_directory=facts_path.parent / "artifacts",
    )


def _read_facts(path: Path) -> dict[str, ThawedJsonValue]:
    """读取并验证子进程发布的颜色事实。"""
    loaded = json.loads(path.read_text(encoding="utf-8"))
    return thaw_object(
        freeze_json(loaded, field_name="PTY color facts"),
        field_name="PTY color facts",
    )


def _wait_for_stage(
    path: Path,
    expected: str,
    *,
    timeout: float = 10.0,
) -> dict[str, ThawedJsonValue]:
    """等待子进程原子发布指定颜色阶段。"""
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
    raise TimeoutError(f"timed out waiting for PTY color stage {expected!r}")


def _acknowledge(path: Path, stage: str) -> None:
    """允许子进程在父进程完成当前 Screen 断言后继续。"""
    path.with_suffix(f".{stage}.ack").write_text("observed", encoding="ascii")


@pytest.mark.parametrize("theme,environment,minimum_colors", [
    ("dark", _TRUECOLOR_TERMINAL, 20),
    ("light", _TRUECOLOR_TERMINAL, 20),
    ("unknown", _TRUECOLOR_TERMINAL, 20),
    ("dark", _ANSI256_TERMINAL, 3),
    ("light", _ANSI256_TERMINAL, 3),
    ("dark", _ANSI16_TERMINAL, 1),
    ("light", _NO_COLOR_TERMINAL, 1),
])
def test_activity_breathing_rhythm_and_color_depth_in_real_tty(tmp_path, theme, environment, minimum_colors):
    facts_path = tmp_path / "facts.json"
    recordings = {}
    paused_color = None
    with _spawn_color_scenario("tool_breathing", theme, facts_path, environment) as terminal:
        for stage, duration, period in (
            ("breathing_thinking", 3.9, 1.8),
            ("breathing_calling", 3.1, 1.35),
            ("breathing_thinking_returned", 3.9, 1.8),
            ("breathing_execution", 3.1, 1.35),
            ("breathing_approval", 0.25, None),
            ("breathing_approval_recorded", 0.25, None),
            ("breathing_review", 3.9, 1.8),
        ):
            _wait_for_stage(facts_path, stage)
            thinking = stage in {"breathing_thinking", "breathing_thinking_returned", "breathing_review"}
            label = "Thinking" if thinking else "Calling remote_tool" if stage == "breathing_calling" else "Inspecting window · Running"
            snapshot = terminal.wait_for_screen_text(label)
            row = next(index for index, line in enumerate(snapshot.visible_lines) if label in line)
            line = snapshot.visible_lines[row]
            dot_column = line.index("•")
            title_column = line.index(label)
            title_style = terminal.screen.cell(row, title_column)
            title_frames = set()
            started = time.perf_counter()
            samples = []
            while time.perf_counter() - started < duration:
                time.sleep(0.02)
                current = terminal.screen.snapshot()
                dot = terminal.screen.cell(row, dot_column)
                assert current.visible_lines[row][:title_column + len(label)] == line[:title_column + len(label)]
                if thinking:
                    title_frames.add(tuple(terminal.screen.cell(row, column).bold for column in range(title_column, title_column + len(label))))
                else:
                    assert current.visible_lines[row] == line
                    assert terminal.screen.cell(row, title_column) == title_style
                assert dot.data == "•" and not dot.bold and not dot.blink
                samples.append((time.perf_counter() - started, dot.foreground))
            colors = {color for _elapsed, color in samples}
            if thinking:
                assert len(title_frames) > 4
            recordings[stage] = samples
            (tmp_path / "breathing-samples.json").write_text(json.dumps(recordings, indent=2), encoding="utf-8")
            assert len(colors) >= (minimum_colors if period is not None else 1)
            if minimum_colors == 1 or period is None:
                assert len(colors) == 1
            if stage == "breathing_approval":
                paused_color = samples[0][1]
            elif stage == "breathing_approval_recorded":
                assert colors == {paused_color}
            if environment.no_color:
                assert colors == {"default"}
            _acknowledge(facts_path, stage)
        facts = _wait_for_stage(facts_path, "breathing_finished")
        frames = _details(facts)["tool_frames"]
        assert isinstance(frames, list) and frames
        for frame in frames:
            assert isinstance(frame, dict)
            assert frame["glyph"] == "•" and not frame["bold"] and not frame["dim"]
        assert _details(facts)["injected_stall_seconds"] == 0.25
        if minimum_colors == 20:
            # PTY 可合并多个重绘。逐帧亮度用真实 renderer 帧，采样屏幕核对颜色和周期。
            rendered_colors = {frame["color"].lower() for frame in frames}
            greens = [int(frame["color"][2:4], 16) for frame in frames]
            assert max(abs(right - left) for left, right in zip(greens, greens[1:])) < 45
            for stage, samples in recordings.items():
                assert all(color.lower() in rendered_colors for _, color in samples), stage
        terminal.wait_for_screen_text("Inspecting window · Completed")
        terminal.save_failure_artifacts(tmp_path / "breathing-recording")
        _acknowledge(facts_path, "breathing_finished")
        assert terminal.wait_for_exit(timeout=10) == 0
    if minimum_colors == 20 and theme in {"dark", "light"}:
        for stage, period in (
            ("breathing_thinking", 1.8), ("breathing_calling", 1.35), ("breathing_thinking_returned", 1.8),
            ("breathing_execution", 1.35), ("breathing_review", 1.8),
        ):
            samples = recordings[stage]
            green = [int(color[2:4], 16) for _elapsed, color in samples]
            peak = max(green) if theme == "dark" else min(green)
            peaks = [samples[index][0] for index in range(1, len(samples)) if green[index] == peak and green[index - 1] != peak]
            assert len(peaks) >= 2, stage
            assert all(abs(right - left - period) < 0.22 for left, right in zip(peaks, peaks[1:])), stage


def _details(
    facts: dict[str, ThawedJsonValue],
) -> dict[str, ThawedJsonValue]:
    """返回经过结构校验的颜色场景明细。"""
    details = facts.get("details")
    if not isinstance(details, dict):
        raise TypeError("PTY color details must be an object")
    return details


def test_tool_breathing_ctrl_c_stays_hidden_while_terminal_is_delayed(tmp_path):
    facts_path = tmp_path / "facts.json"
    with _spawn_color_scenario("tool_breathing_cancel", "dark", facts_path, _TRUECOLOR_TERMINAL) as terminal:
        for stage, label in (
            ("breathing_thinking", "Thinking"), ("breathing_calling", "Calling remote_tool"),
            ("breathing_thinking_returned", "Thinking"),
        ):
            _wait_for_stage(facts_path, stage)
            terminal.wait_for_screen_text(label)
            _acknowledge(facts_path, stage)
        for stage in (
            "breathing_execution", "breathing_approval", "breathing_approval_recorded",
            "breathing_review", "breathing_cancel_ready",
        ):
            _wait_for_stage(facts_path, stage)
            if stage in {"breathing_review", "breathing_cancel_ready"}:
                terminal.wait_for_screen_text("Inspecting window · Completed")
                terminal.wait_for_screen_text("Thinking")
            else:
                terminal.wait_for_screen_text("Inspecting window · Running")
            _acknowledge(facts_path, stage)
        terminal.send_key(PtyKey.CTRL_C)
        facts = _wait_for_stage(facts_path, "breathing_cancel_pending")
        assert _details(facts)["pending_terminal"] is True
        assert _details(facts)["old_animation_hidden"] is True
        for _ in range(10):
            time.sleep(0.04)
            assert "Thinking" not in terminal.screen.snapshot().visible_text
        _acknowledge(facts_path, "breathing_cancel_pending")
        _wait_for_stage(facts_path, "breathing_finished")
        for _ in range(5):
            time.sleep(0.04)
            assert "Thinking" not in terminal.screen.snapshot().visible_text
        terminal.save_failure_artifacts(tmp_path / "breathing-cancel-recording")
        _acknowledge(facts_path, "breathing_finished")
        assert terminal.wait_for_exit(timeout=10) == 0


def _screen_has_concrete_color(
    terminal: TerminalHarness,
    snapshot: TerminalSnapshot,
) -> bool:
    """判断当前可见非空单元格是否实际携带前景或背景色。"""
    for row, line in enumerate(snapshot.visible_lines):
        for column in range(len(line)):
            cell = terminal.screen.cell(row, column)
            if not cell.data.strip():
                continue
            if cell.foreground != "default" or cell.background != "default":
                return True
    return False


def _assert_style_color_contract(
    details: dict[str, ThawedJsonValue],
    *,
    expect_color: bool,
) -> None:
    """核对 Application 的语义样式是否遵守有效色深。"""
    styles = details.get("styles_initial")
    if not isinstance(styles, dict):
        raise TypeError("PTY color styles must be an object")
    concrete_colors = 0
    for style in styles.values():
        if not isinstance(style, dict):
            raise TypeError("PTY color style must be an object")
        foreground = style.get("foreground")
        background = style.get("background")
        if foreground != "default" or background != "default":
            concrete_colors += 1
    assert (concrete_colors > 0) is expect_color


def _assert_modes_restored(terminal: TerminalHarness) -> None:
    """核对退出后 focus、paste、光标和同步输出模式均已恢复。"""
    modes = tuple(event.mode for event in terminal.mode_events)
    for enabled, disabled in (
        (
            TerminalMode.FOCUS_REPORTING_ENABLED,
            TerminalMode.FOCUS_REPORTING_DISABLED,
        ),
        (
            TerminalMode.BRACKETED_PASTE_ENABLED,
            TerminalMode.BRACKETED_PASTE_DISABLED,
        ),
        (
            TerminalMode.SYNCHRONIZED_OUTPUT_ENABLED,
            TerminalMode.SYNCHRONIZED_OUTPUT_DISABLED,
        ),
    ):
        assert modes.count(enabled) == modes.count(disabled)
    assert TerminalMode.CURSOR_HIDDEN in modes
    assert TerminalMode.CURSOR_SHOWN in modes
    assert modes.index(TerminalMode.CURSOR_HIDDEN) < max(
        index
        for index, mode in enumerate(modes)
        if mode is TerminalMode.CURSOR_SHOWN
    )


@pytest.mark.parametrize(
    (
        "terminal_environment",
        "theme",
        "expected_level",
        "expected_depth",
        "expect_color",
    ),
    (
        pytest.param(
            _TRUECOLOR_TERMINAL,
            "dark",
            "truecolor",
            "DEPTH_24_BIT",
            True,
            id="truecolor-dark",
        ),
        pytest.param(
            _TRUECOLOR_TERMINAL,
            "light",
            "truecolor",
            "DEPTH_24_BIT",
            True,
            id="truecolor-light",
        ),
        pytest.param(
            _ANSI256_TERMINAL,
            "dark",
            "ansi256",
            "DEPTH_8_BIT",
            True,
            id="ansi256-dark",
        ),
        pytest.param(
            _ANSI256_TERMINAL,
            "light",
            "ansi256",
            "DEPTH_8_BIT",
            True,
            id="ansi256-light",
        ),
        pytest.param(
            _ANSI16_TERMINAL,
            "dark",
            "ansi16",
            "DEPTH_4_BIT",
            True,
            id="ansi16-dark",
        ),
        pytest.param(
            _ANSI16_TERMINAL,
            "light",
            "ansi16",
            "DEPTH_4_BIT",
            True,
            id="ansi16-light",
        ),
        pytest.param(
            _NO_COLOR_TERMINAL,
            "dark",
            "none",
            "DEPTH_1_BIT",
            False,
            id="no-color-dark",
        ),
        pytest.param(
            _NO_COLOR_TERMINAL,
            "light",
            "none",
            "DEPTH_1_BIT",
            False,
            id="no-color-light",
        ),
    ),
)
def test_real_tui_color_matrix_preserves_screen_and_business_facts(
    tmp_path: Path,
    terminal_environment: TerminalEnvironment,
    theme: str,
    expected_level: str,
    expected_depth: str,
    expect_color: bool,
) -> None:
    """验证色深和主题矩阵在真实 TUI 全流程中保持可读与无泄漏。"""
    facts_path = tmp_path / "facts.json"
    artifacts = tmp_path / "artifacts"
    with _spawn_color_scenario(
        "full",
        theme,
        facts_path,
        terminal_environment,
    ) as terminal:
        try:
            input_facts = _wait_for_stage(facts_path, "input_ready")
            input_details = _details(input_facts)
            assert input_details["raw_color_level"] == expected_level
            assert input_details["effective_color_level"] == expected_level
            assert input_details["color_depth"] == expected_depth
            _assert_style_color_contract(
                input_details,
                expect_color=expect_color,
            )
            footer = terminal.wait_for_screen_text("color-workspace")
            row = next(index for index, line in enumerate(footer.visible_lines) if "color-model" in line)
            cells = [terminal.screen.cell(row, footer.visible_lines[row].index(label))
                     for label in (const.APP_DESC, "color-model", "full access", "color-workspace", "·")]
            assert cells[0].bold
            assert all(cell.background == "default" for cell in cells)
            if expected_level in {"truecolor", "ansi256"}:
                assert len({cell.foreground for cell in cells}) == len(cells)
                assert all(not cell.bold for cell in cells[1:])
            terminal.save_failure_artifacts(tmp_path / "footer")
            terminal.write_user_text("/f")
            _acknowledge(facts_path, "input_ready")

            completion_facts = _wait_for_stage(facts_path, "completion")
            completion = terminal.wait_for_screen_text("fork")
            assert _details(completion_facts)["completion_open"] is True
            assert _screen_has_concrete_color(terminal, completion) is expect_color
            terminal.send_key(PtyKey.ESCAPE)
            _acknowledge(facts_path, "completion")

            turn_facts = _wait_for_stage(facts_path, "turn_surfaces")
            turn_snapshot = terminal.wait_for_screen_text("COLOR PENDING STEER")
            assert "COLOR REJECTED STEER" in turn_snapshot.visible_text
            assert "COLOR QUEUED MESSAGE" in turn_snapshot.visible_text
            assert "Retrying" in turn_snapshot.visible_text
            turn_details = _details(turn_facts)
            assert turn_details["pending_active"] is True
            assert turn_details["rejected_active"] is True
            assert turn_details["queued_active"] is True
            _acknowledge(facts_path, "turn_surfaces")

            diff_facts = _wait_for_stage(facts_path, "diff")
            terminal.wait_for_screen_text("COLOR DIFF ADD")
            assert _details(diff_facts)["diff_rendered"] is True
            _acknowledge(facts_path, "diff")

            initial_facts = _wait_for_stage(facts_path, "approval_initial")
            terminal.wait_for_screen_text('run tool "delete_color_record"?')
            assert _details(initial_facts)["approval_selected_index"] == 0
            terminal.write_user(b"\x1b[B")
            _acknowledge(facts_path, "approval_initial")

            moved_facts = _wait_for_stage(facts_path, "approval_moved")
            assert _details(moved_facts)["approval_moved_index"] == 1
            terminal.send_key(PtyKey.ENTER)
            _acknowledge(facts_path, "approval_moved")

            _wait_for_stage(facts_path, "overlay_ready")
            terminal.write_user(b"\x14")
            _acknowledge(facts_path, "overlay_ready")

            _wait_for_stage(facts_path, "overlay_open")
            terminal.wait_for_screen_text("COLOR OVERLAY ROW")
            terminal.write_user(b"\x1b[5~")
            _acknowledge(facts_path, "overlay_open")

            scrolled_facts = _wait_for_stage(facts_path, "overlay_scrolled")
            scrolled_details = _details(scrolled_facts)
            assert (
                scrolled_details["overlay_scrolled_offset"]
                != scrolled_details["overlay_initial_offset"]
            )
            assert scrolled_details["styles_final"] == scrolled_details["styles_initial"]
            terminal.write_user(b"\x14")
            _acknowledge(facts_path, "overlay_scrolled")

            assert terminal.wait_for_exit(timeout=10.0) == 0
            final_facts = _read_facts(facts_path)
            assert final_facts["stage"] == "complete"
            assert _details(final_facts)["probe_calls"] == 1
            terminal.session.wait_for_output("PTY RESET SENTINEL")
            raw_output = terminal.diagnostics().raw_output
            assert bool(_CONCRETE_COLOR_SGR.search(raw_output)) is expect_color
            _assert_modes_restored(terminal)
        finally:
            terminal.save_failure_artifacts(artifacts)


@pytest.mark.parametrize("columns", (100, 32))
@pytest.mark.parametrize(
    ("terminal_environment", "theme", "expect_color"),
    (
        pytest.param(_TRUECOLOR_TERMINAL, "dark", True, id="dark"),
        pytest.param(_TRUECOLOR_TERMINAL, "light", True, id="light"),
        pytest.param(_NO_COLOR_TERMINAL, "dark", False, id="no-color"),
    ),
)
def test_real_tui_mcp_menu_prefixes_and_original_status_layout(
    tmp_path: Path,
    columns: int,
    terminal_environment: TerminalEnvironment,
    theme: str,
    expect_color: bool,
) -> None:
    facts_path = tmp_path / "facts.json"
    with _spawn_color_scenario(
        "mcp_display",
        theme,
        facts_path,
        terminal_environment,
        size=TerminalSize(rows=28, columns=columns),
    ) as terminal:
        try:
            menu_facts = _wait_for_stage(facts_path, "mcp_menu")
            details = _details(menu_facts)
            _assert_style_color_contract(details, expect_color=expect_color)
            styles = details["styles_initial"]
            assert isinstance(styles, dict)
            for name in (
                "tui-menu.index",
                "tui-menu.index.active",
                "tui-menu.index.disabled",
                "approval-option nodim",
                "approval-option-selected nodim",
            ):
                style = styles[name]
                assert isinstance(style, dict)
                assert style["dim"] is False
            menu = terminal.wait_for_screen_text("2. Docs API")
            assert "1. Alpha" in menu.visible_text
            _acknowledge(facts_path, "mcp_menu")
            terminal.write_user(b"\x1b[B")

            _wait_for_stage(facts_path, "mcp_moved")
            terminal.wait_for_screen_text("› 2. Docs API")
            _acknowledge(facts_path, "mcp_moved")
            terminal.send_key(PtyKey.ENTER)

            action_facts = _wait_for_stage(facts_path, "mcp_actions")
            assert _details(action_facts)["selected_action"] == "status"
            terminal.wait_for_screen_text("5. status")
            _acknowledge(facts_path, "mcp_actions")
            terminal.send_key(PtyKey.ENTER)

            status_facts = _wait_for_stage(facts_path, "mcp_status")
            status_details = _details(status_facts)
            status_text = status_details["mcp_status_text"]
            assert isinstance(status_text, str)
            compact = " ".join(status_text.split())
            assert "/mcp" in status_text
            assert "🔌  MCP Tools" in status_text
            assert "  • Docs API" in status_text
            assert "Connection: ready" in compact
            assert "Config: disabled (temporary connection)" in compact
            assert "Tools: ping" in compact
            assert "Discovered: 3" in compact
            assert "Filtered: 2" in compact
            assert "Alpha" not in status_text
            assert status_details["menu_active"] is False
            snapshot = terminal.wait_for_screen_text("Filtered: 2")
            assert "MCP Tools" in snapshot.visible_text
            assert "• Docs API" in snapshot.visible_text
            assert "Tools: ping" in snapshot.visible_text
            _acknowledge(facts_path, "mcp_status")

            _wait_for_stage(facts_path, "mcp_result")
            result = terminal.wait_for_screen_text("└ Docs API: disabled")
            row, line = next(
                (row, line) for row, line in enumerate(result.visible_lines)
                if "└ Docs API: disabled" in line
            )
            assert line.startswith("  └ Docs API: disabled")
            for column in range(line.index("Docs API"), line.index("disabled") + len("disabled")):
                assert terminal.screen.cell(row, column).foreground == "default"
            _acknowledge(facts_path, "mcp_result")

            assert terminal.wait_for_exit(timeout=10.0) == 0
            assert _read_facts(facts_path)["stage"] == "complete"
            terminal.session.wait_for_output("PTY RESET SENTINEL")
            _assert_modes_restored(terminal)
        finally:
            terminal.save_failure_artifacts(tmp_path / "artifacts")


@pytest.mark.parametrize(
    ("scenario", "theme", "expected_exit"),
    (
        pytest.param("cancel", "partial", 23, id="cancel-partial-theme"),
        pytest.param("failure", "unknown", 24, id="failure-unknown-theme"),
    ),
)
def test_real_tui_color_exit_restores_terminal_modes(
    tmp_path: Path,
    scenario: str,
    theme: str,
    expected_exit: int,
) -> None:
    """验证着色帧取消或异常退出后终端样式与模式均收敛。"""
    facts_path = tmp_path / "facts.json"
    artifacts = tmp_path / "artifacts"
    with _spawn_color_scenario(
        scenario,
        theme,
        facts_path,
        _TRUECOLOR_TERMINAL,
    ) as terminal:
        try:
            facts = _wait_for_stage(facts_path, "exit_styled")
            snapshot = terminal.wait_for_screen_text(f"COLOR {scenario.upper()} EXIT")
            assert _screen_has_concrete_color(terminal, snapshot)
            assert _details(facts)["effective_color_level"] == "truecolor"
            _acknowledge(facts_path, "exit_styled")
            assert terminal.wait_for_exit(timeout=10.0) == expected_exit
            terminal.session.wait_for_output("PTY RESET SENTINEL")
            final_facts = _read_facts(facts_path)
            assert _details(final_facts)["probe_calls"] == 1
            _assert_modes_restored(terminal)
        finally:
            terminal.save_failure_artifacts(artifacts)
