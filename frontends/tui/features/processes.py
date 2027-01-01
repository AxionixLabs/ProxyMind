# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing

from prompt_toolkit.utils import get_cwidth

from agent.ports.presentation import (
    ApplicationView,
    TextSpan,
)
from agent.ports.process_tools import KernelTerminal
from agent.protocol.failures import failure_message
from frontends.terminal.text import sanitize_terminal_line
from ..core.models import FragmentBlock
from ..core.styles import (
    BODY_STYLE,
    BRIGHT_STYLE,
    fragment_block,
)
from ..rendering.fragments import clip_text

if typing.TYPE_CHECKING:
    from ..application import TuiApplicationHost
    from ..runtime.ports import ProcessRuntimePort


PS_STREAM_VISIBLE_PROCESSES = 3
PS_HISTORY_VISIBLE_PROCESSES = 16
PROCESS_STATUS_EVENT_WAIT_SEC = 3.0


def terminal_status(count: int) -> str:
    """根据内核返回的终端数量生成单行状态。"""
    if not count:
        return ""
    plural = "" if count == 1 else "s"
    return f"{count} background terminal{plural} running · /ps to view · /stop to close"


async def monitor_exec_status(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
) -> None:
    """空闲时刷新当前线程的终端数量，避免将前台命令计入后台。"""
    turn_finished = asyncio.Event()
    unsubscribe = runtime.add_turn_finished_callback(turn_finished.set)
    stop = asyncio.create_task(host.lifecycle.stop_event.wait(), name="terminal status stop")
    try:
        while not host.lifecycle.stop_event.is_set():
            turn_finished.clear()
            if not runtime.execution_active:
                try:
                    terminals = await host.terminals.running()
                except RuntimeError:
                    terminals = ()
                if not runtime.execution_active and not turn_finished.is_set():
                    runtime.set_process_status_label(terminal_status(len(terminals)))
            if host.lifecycle.stop_event.is_set():
                break

            refresh = asyncio.create_task(turn_finished.wait(), name="terminal status refresh")
            try:
                await asyncio.wait(
                    (stop, refresh), timeout=PROCESS_STATUS_EVENT_WAIT_SEC,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                refresh.cancel()
                await asyncio.gather(refresh, return_exceptions=True)
    finally:
        unsubscribe()
        stop.cancel()
        await asyncio.gather(stop, return_exceptions=True)
        runtime.set_process_status_label("")


async def stop_all_exec_sessions(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
) -> None:
    """只请求内核停止当前线程的后台终端。"""
    application = host.frontend.application
    application.emit(ApplicationView(
        type="tui.exec.stopping",
        renderable=fragment_block(
            TextSpan("• ", BODY_STYLE),
            TextSpan("Stopping all background terminals.", BRIGHT_STYLE),
        ),
    ))
    try:
        failures = await host.terminals.stop_all()
    except RuntimeError as error:
        detail = failure_message(error, "Could not stop background terminals.")
    else:
        if not failures:
            runtime.set_process_status_label("")
            return
        detail = f"Terminals not stopped: {', '.join(failures)}"
    application.emit(ApplicationView(
        type="tui.exec.stop_failed",
        renderable=fragment_block(TextSpan(sanitize_terminal_line(detail), BODY_STYLE)),
    ))


async def manage_exec_sessions(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
) -> bool:
    """在主历史中追加当前线程的内核终端清单。"""
    await _append_exec_snapshot(runtime, host, limit=PS_HISTORY_VISIBLE_PROCESSES)
    return True


async def append_exec_stream_snapshot(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
) -> None:
    """在模型流式期间追加精简的内核终端清单。"""
    await _append_exec_snapshot(runtime, host, limit=PS_STREAM_VISIBLE_PROCESSES)


def _terminal_details(item: KernelTerminal) -> str:
    """显示内核实际返回的进程统计与执行目录。"""
    details = [f"Process {item.process_id}"]
    if item.os_pid is not None:
        details.append(f"PID {item.os_pid}")
    if item.cpu_percent is not None:
        details.append(f"CPU {item.cpu_percent:g}%")
    if item.rss_kb is not None:
        details.append(f"RSS {item.rss_kb} KB")
    if item.cwd:
        details.append(item.cwd)
    return " · ".join(details)


async def _append_exec_snapshot(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
    *,
    limit: int,
) -> None:
    """在内核查询失败时明确显示错误，不将其误报为空列表。"""
    fragments = [
        ("class:prompt.command.slash", "/ps"),
        ("", "\n\n"),
        ("class:ps.title", "Background terminals"),
        ("", "\n"),
    ]

    def row(prefix: str, text: str, style: str = "class:ps.stream") -> None:
        """对元数据做终端清理并限制展示宽度。"""
        width = max(1, runtime.terminal_width - get_cwidth(prefix))
        fragments.extend((
            ("class:ps.stream", "\n" + prefix),
            (style, clip_text(sanitize_terminal_line(text), width=width)),
        ))

    try:
        terminals = await host.terminals.running()
    except RuntimeError as error:
        row("  • ", failure_message(error, "Could not list processes."))
    else:
        if not terminals:
            row("  • ", "No background terminals running.", "class:ps.meta")
        for item in terminals[:limit]:
            row("  • ", item.command or "(unknown command)", "class:ps.stream.command")
            row("    ↳ ", _terminal_details(item))
        if len(terminals) > limit:
            row("  … ", f"and {len(terminals) - limit} more running")
    runtime.append_block(FragmentBlock(tuple(fragments)), kind="operation")


if __name__ == '__main__':
    pass
