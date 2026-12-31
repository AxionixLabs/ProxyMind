# -*- coding: utf-8 -*-

import asyncio
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest
from agent.harness.process_lifecycle import ProcessLifecycle
from agent.ports.process_tools import KernelTerminal
from prompt_toolkit.utils import get_cwidth

from frontends.tui.core.process_status import TuiProcessStatus
from frontends.tui.core.models import FragmentBlock
from frontends.tui.core.render import fragments_text
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.features.processes import (
    monitor_exec_status,
    terminal_status,
)


def test_process_status_is_a_dedicated_optional_row() -> None:
    runtime = TuiRuntime()

    assert runtime.screen._process_status_height() == 0


    runtime.set_process_status_label("pytest -q · +2")

    assert runtime.screen._process_status_height() == 1
    rendered = fragments_text(runtime.screen.process_status.fragments())
    assert rendered[0] in {"◦", "•"}
    assert rendered[1:] == " pytest -q · +2"
    assert "pytest -q" not in fragments_text(
        runtime.screen._footer_fragments()
    )
    bottom_children = runtime.screen.bottom_pane_area.content.children
    assert bottom_children.index(runtime.screen.status_window) < (
        bottom_children.index(runtime.screen.process_status_window)
    ) < bottom_children.index(runtime.screen.queued_window)
    command_fragment = next(
        fragment
        for fragment in runtime.screen.process_status.fragments()
        if fragment[1] == "pytest -q · +2"
    )
    assert command_fragment[0] != "class:process-status.background"

    runtime.set_process_status_label("")

    assert runtime.screen._process_status_height() == 0


@pytest.mark.parametrize(("width", "expected"), [
    (100, " · 2 background terminals running · /ps to view · /stop to close"),
    (50, " · 2 background terminals running · /ps to view"),
    (35, " · 2 background terminals running"),
    (25, ""),
])
def test_inline_process_actions_are_omitted_as_complete_segments(width, expected) -> None:
    status = TuiProcessStatus(invalidate=lambda: None, get_width=lambda: width)
    status.set_label("2 background terminals running · /ps to view · /stop to close")
    assert fragments_text(status.inline_fragments(available_width=width)) == expected


def test_process_status_is_inline_when_activity_is_visible() -> None:
    runtime = TuiRuntime()
    runtime.screen.set_activity_renderable(
        FragmentBlock((("class:status", "• Thinking"),)),
    )
    runtime.set_process_status_label("ping -t 8.8.8.8")

    assert runtime.screen._process_status_height() == 0
    rendered = fragments_text(runtime.screen._status_fragments())
    assert rendered == (
        "• Thinking · ping -t 8.8.8.8"
    )

    runtime.set_process_status_label(
        "1 background terminal running · /ps to view · /stop to close"
    )
    inline = runtime.screen.process_status.inline_fragments()
    assert all(
        style == "class:process-status.background"
        for style, text in inline
        if text.strip()
    )


def test_terminal_status_uses_actual_terminal_count() -> None:
    assert terminal_status(0) == ""
    assert terminal_status(1) == "1 background terminal running · /ps to view · /stop to close"
    assert terminal_status(2) == "2 background terminals running · /ps to view · /stop to close"


def test_process_status_footer_is_static_dim() -> None:
    status = TuiRuntime().screen.process_status
    status.set_label("1 background terminal running · /ps to view · /stop to close")

    fragments = status.fragments()

    suffix = [
        fragment
        for fragment in fragments
        if fragment[0] == "class:process-status.background"
    ]
    assert suffix
    assert all(style == "class:process-status.background" for style, _ in suffix)
    assert "1 background terminal running" in fragments_text(suffix)
    action = [
        fragment
        for fragment in fragments
        if fragment[0] == "class:process-status.action"
    ]
    assert [text for _style, text in action] == ["/ps", "/stop"]
    assert " to view" in fragments_text(suffix)
    assert " to close" in fragments_text(suffix)


def test_process_status_summary_respects_terminal_display_width() -> None:
    label = terminal_status(2)

    status = TuiRuntime().screen.process_status
    status._get_width = lambda: 20
    status.set_label(label)
    rendered = fragments_text(status.fragments())

    assert get_cwidth(rendered) <= 20
    assert "exec" not in rendered


def test_process_status_remains_static() -> None:
    status = TuiProcessStatus(
        invalidate=lambda: None,
        get_width=lambda: 80,
    )

    status.set_label("adb logcat · +2")
    first = status.fragments()
    second = status.fragments()

    assert fragments_text(first) == "• adb logcat · +2"
    assert second == first


@pytest.mark.anyio
async def test_process_status_breathes_without_activity_slot() -> None:
    invalidate = Mock()

    runtime = TuiRuntime()
    status = runtime.screen.process_status
    status._invalidate = invalidate

    runtime.set_process_status_label("ping -t 8.8.8.8")
    first_refresh_count = invalidate.call_count
    assert runtime.activity.active is False

    await asyncio.sleep(0)
    assert invalidate.call_count > first_refresh_count
    assert runtime.activity.active is False

    runtime.set_process_status_label("")
    stopped_refresh_count = invalidate.call_count
    await asyncio.sleep(0)
    assert invalidate.call_count == stopped_refresh_count


def test_process_status_filters_controls_before_clipping() -> None:
    status = TuiProcessStatus(
        invalidate=lambda: None,
        get_width=lambda: 30,
    )

    status.set_label("id\tdevice\x1b]52;c;payload\x1b\\")
    rendered = fragments_text(status.fragments())

    assert "\x1b" not in rendered
    assert "payload" not in rendered
    assert get_cwidth(rendered) <= 30


@pytest.mark.anyio
async def test_terminal_monitor_skips_foreground_and_refreshes_when_turn_ends():
    runtime = TuiRuntime()
    runtime.set_execution_active(True)
    lifecycle = ProcessLifecycle()
    terminals = SimpleNamespace(running=AsyncMock(return_value=(
        KernelTerminal("call", "12", "pytest", "/work"),
    )))
    host = SimpleNamespace(terminals=terminals, lifecycle=lifecycle)
    monitor = asyncio.create_task(monitor_exec_status(runtime, host))
    try:
        await asyncio.sleep(0)
        terminals.running.assert_not_awaited()
        runtime.set_execution_active(False)
        async with asyncio.timeout(2):
            while not runtime.screen.process_status.label:
                await asyncio.sleep(0)
        assert runtime.screen.process_status.label == terminal_status(1)
        terminals.running.assert_awaited_once()
    finally:
        lifecycle.stop_event.set()
        await asyncio.wait_for(monitor, timeout=1)
        assert not runtime.screen.process_status.label
        assert not runtime._turn_finished_callbacks
        await runtime.close()
