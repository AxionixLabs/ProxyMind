# -*- coding: utf-8 -*-

"""验证终端只通过内核管理后台命令。"""

from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest

from agent.ports.process_tools import KernelTerminal
from frontends.tui.core.render import fragments_text
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.features.processes import (
    append_exec_stream_snapshot,
    manage_exec_sessions,
    stop_all_exec_sessions,
)
from frontends.tui.features.shell import parse_shell_escape


def _host(*items):
    return SimpleNamespace(
        terminals=SimpleNamespace(running=AsyncMock(return_value=items), stop_all=AsyncMock(return_value=())),
        frontend=SimpleNamespace(application=Mock()),
    )


def test_empty_shell_mode_submission_is_silent() -> None:
    runtime = TuiRuntime()
    runtime.input_model.set_shell_mode(True)

    handled = runtime.submissions.accept_input(runtime.screen.input.buffer)

    assert not handled
    assert runtime.submissions.message_queue.empty()
    assert runtime.input_model.shell_mode


@pytest.mark.parametrize(("text", "command"), [
    ("!echo hello | sort", "echo hello | sort"), ("!   ", ""), (" !echo", None), ("hello", None),
])
def test_only_explicit_bang_input_uses_kernel_shell(text, command):
    assert parse_shell_escape(text) == command


@pytest.mark.anyio
async def test_ps_empty_list_and_stop_use_kernel_only():
    runtime = TuiRuntime()
    host = _host()
    assert await manage_exec_sessions(runtime, host)
    cell = runtime.document.blocks[-1]
    assert cell.kind == "operation"
    assert fragments_text(cell.display_block.fragments) == (
        "/ps\n\nBackground terminals\n\n  • No background terminals running."
    )
    host.terminals.running.assert_awaited_once_with()
    runtime.set_process_status_label("one terminal")
    await stop_all_exec_sessions(runtime, host)
    host.terminals.stop_all.assert_awaited_once_with()
    assert runtime.screen.process_status.label == ""
    assert host.frontend.application.emit.call_args.args[0].type == "tui.exec.stopping"


@pytest.mark.anyio
async def test_ps_displays_kernel_details_without_fabricating_output():
    runtime = TuiRuntime()
    runtime.screen._output_size = lambda: (120, 24)
    host = _host(KernelTerminal("call", "17", "sleep 9", "/work", 220, 0.0, 512))
    await manage_exec_sessions(runtime, host)
    text = fragments_text(runtime.document.blocks[-1].display_block.fragments)
    assert "sleep 9" in text
    assert "Process 17 · PID 220 · CPU 0% · RSS 512 KB · /work" in text
    assert "waiting for output" not in text
    host.terminals.stop_all.return_value = ("17",)
    await stop_all_exec_sessions(runtime, host)
    host.terminals.stop_all.assert_awaited_once_with()
    failure = host.frontend.application.emit.call_args.args[0]
    assert failure.type == "tui.exec.stop_failed"
    assert "17" in fragments_text(failure.renderable.fragments)


@pytest.mark.anyio
async def test_ps_and_stop_report_kernel_failure_without_retry():
    runtime = TuiRuntime()
    host = _host()
    host.terminals.running.side_effect = RuntimeError("Connection closed")
    host.terminals.stop_all.side_effect = RuntimeError("Terminal changed")
    await manage_exec_sessions(runtime, host)
    text = fragments_text(runtime.document.blocks[-1].display_block.fragments)
    assert "Listing failed" in text and "Connection closed" in text
    assert "No background terminals" not in text
    await stop_all_exec_sessions(runtime, host)
    host.terminals.stop_all.assert_awaited_once_with()
    failure = host.frontend.application.emit.call_args.args[0]
    assert failure.type == "tui.exec.stop_failed"
    assert "Terminal changed" in fragments_text(failure.renderable.fragments)


@pytest.mark.anyio
async def test_streaming_ps_limits_terminal_count_and_sanitizes_control_sequences():
    runtime = TuiRuntime()
    host = _host(*(
        KernelTerminal(f"call-{i}", str(i), f"command-{i}\x1b]52;c;hidden\x07", "/work")
        for i in range(4)
    ))
    await append_exec_stream_snapshot(runtime, host)
    text = fragments_text(runtime.document.blocks[-1].display_block.fragments)
    assert "command-0" in text and "command-2" in text
    assert "command-3" not in text and "and 1 more running" in text
    assert "hidden" not in text
    assert not runtime.screen.menu.active
