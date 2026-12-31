# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import shutil
import typing
from functools import partial

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.utils import get_cwidth

from agent.application.views.tools import NativeToolResultView
from agent.ports.process_tools import (
    KernelTerminal,
    ProcessSessionSnapshot,
)
from agent.ports.presentation import (
    ApplicationSink,
    ApplicationView
)
from agent.ports.presentation import TextSpan
from frontends.terminal.capabilities import (
    DEGRADED_TERMINAL_CAPABILITIES,
    TerminalCapabilities,
)
from frontends.terminal.text import sanitize_terminal_text
from frontends.terminal.shell_cell import (
    ShellCellState,
    project_shell_receipt,
)
from frontends.terminal.renderers.dispatch import (
    render_presentation_raw_view,
    render_presentation_transcript_view,
    render_presentation_view,
)
from ..adapters.presentation import render_presentation_fragment_block
from ..adapters.shell_cell import (
    exec_session_user_shell_block,
)
from .context import (
    exec_status_display_label,
    split_exec_snapshot_by_origin
)
from .summary import (
    CommandSummary,
    command_summary_text,
    command_summary_title_parts,
)
from ..core.models import FragmentBlock
from ..core.styles import (
    BODY_STYLE,
    BRIGHT_STYLE,
    fragment_block,
    styled_fragment_block,
)
from ..rendering.fragments import clip_text

if typing.TYPE_CHECKING:
    from ..application import TuiApplicationHost
    from ..runtime.ports import ProcessRuntimePort

PS_OUTPUT_LIMIT: int = 120000
PS_VISIBLE_OUTPUT_LINES: int = 8
PS_STREAM_VISIBLE_PROCESSES: int = 3
PS_HISTORY_VISIBLE_PROCESSES: int = 16
PS_STREAM_OUTPUT_LINES: int = 3

PROCESS_STATUS_EVENT_WAIT_SEC: float = 3.0

SHELL_ACTIVITY_FRAME_SEC: float = 0.08

ExecSnapshotMode: typing.TypeAlias = typing.Literal[
    "stream",
    "history",
]


async def monitor_exec_status(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
) -> None:
    """同步后台命令会话摘要到 TUI 专属状态行。"""
    revision = -1
    completed_sessions: set[str] = set()
    turn_finished = asyncio.Event()
    unsubscribe = runtime.add_turn_finished_callback(turn_finished.set)
    try:
        while not host.lifecycle.stop_event.is_set():
            turn_finished.clear()
            remote = runtime.context.remote
            snapshot = {} if remote else await host.workspace_runtime.coding.running_exec_sessions()
            executions = () if remote else await host.workspace_runtime.coding.exec_session_snapshots()
            if remote != runtime.context.remote:
                continue
            completed_sessions.intersection_update(
                execution.session_id for execution in executions
            )
            for execution in executions:
                if (
                    not execution.completed
                    or execution.session_id in completed_sessions
                ):
                    continue
                if runtime.consume_suppressed_process_completion(
                    execution.session_id,
                ):
                    completed_sessions.add(execution.session_id)
                    continue
                if (execution.cid, execution.sid) != (
                    host.conversation.cid, host.conversation.sid,
                ):
                    continue
                _append_exec_completion(runtime, execution)
                completed_sessions.add(execution.session_id)
            filtered = _without_running_session(
                snapshot,
                runtime.inline_process_session_id,
                runtime=runtime,
            )
            # 活动轮次内核列表同时包含前台命令，收束后重新核对才显示后台数量。
            if not runtime.execution_active:
                try:
                    terminals = await host.terminals.running()
                except RuntimeError:
                    terminals = ()
                if remote != runtime.context.remote:
                    continue
                if not runtime.execution_active and not turn_finished.is_set():
                    filtered["items"].extend(_kernel_snapshot(item) for item in terminals)
            model_snapshot, user_shell_snapshot = split_exec_snapshot_by_origin(filtered)
            _set_exec_status(runtime, model_snapshot)
            _set_user_shell_status(runtime, user_shell_snapshot)
            _set_background_shell_status(runtime, filtered)
            revision = int(snapshot.get("revision", revision))

            change_task = asyncio.create_task(
                asyncio.sleep(PROCESS_STATUS_EVENT_WAIT_SEC) if remote
                else host.workspace_runtime.coding.wait_exec_sessions_update(
                    revision=revision,
                    timeout_sec=PROCESS_STATUS_EVENT_WAIT_SEC,
                ),
                name="process status event wait",
            )
            stop_task = asyncio.create_task(
                host.lifecycle.stop_event.wait(),
                name="process status stop wait",
            )
            turn_task = asyncio.create_task(turn_finished.wait(), name="process status turn completion")
            wait_tasks = {change_task, stop_task, turn_task}
            try:
                done, _pending = await asyncio.wait(
                    wait_tasks,
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                for task in wait_tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*wait_tasks, return_exceptions=True)

            if stop_task in done:
                break
            if change_task not in done:
                continue

            change = change_task.result()
            if isinstance(change, dict) and change.get("changed"):
                revision = int(change.get("revision", revision))

    finally:
        unsubscribe()
        runtime.set_process_status_label("")
        runtime.set_user_shell_status_label("")
        runtime.set_background_shell_status_label("")


def _append_exec_completion(
    runtime: "ProcessRuntimePort",
    execution: ProcessSessionSnapshot,
) -> None:
    """从独立进程完成事实提交原始命令及完整保留输出。"""
    if not execution.completed or execution.exit_code is None:
        raise ValueError("process completion requires a drained exit result")
    view = NativeToolResultView(
        name="exec_command",
        call_id=execution.call_id,
        arguments={"command": execution.command, "cwd": execution.cwd},
        status="completed" if execution.exit_code == 0 else "failed",
        cost_ms=execution.elapsed_ms,
        data={
            "command": execution.command,
            "cwd": execution.cwd,
            "session_id": execution.session_id,
            "status": "exited",
            "exit_code": execution.exit_code,
            "elapsed_ms": execution.elapsed_ms,
            "output": "\n".join(execution.output_lines),
            "output_lines": list(execution.output_lines),
            "output_lines_dropped": execution.dropped_lines,
            "truncated": execution.dropped_lines > 0,
        },
    )
    blocks = render_presentation_view(
        view, terminal_width=runtime.terminal_width, measure_width=get_cwidth,
        terminal_capabilities=runtime.terminal_capabilities,
    )
    transcripts = render_presentation_transcript_view(view)
    raw = render_presentation_raw_view(view)
    for index, (block, transcript, raw_text) in enumerate(zip(
        blocks, transcripts, raw, strict=True,
    )):
        runtime.append_history_block(
            styled_fragment_block(block),
            kind="operation",
            transcript_block=styled_fragment_block(transcript),
            source=view,
            raw_text=raw_text,
            display_renderer=partial(
                render_presentation_fragment_block, view, index, block_count=len(blocks),
                terminal_capabilities=runtime.terminal_capabilities,
            ),
            display_render_width=runtime.terminal_width,
        )


def _set_exec_status(
    runtime: "ProcessRuntimePort",
    snapshot: typing.Any,
    *,
    excluded_session_id: str = ""
) -> None:
    """更新排除当前前台会话后的后台进程摘要。"""
    filtered = _without_running_session(
        snapshot,
        excluded_session_id,
        runtime=runtime,
    )

    runtime.set_process_status_label(exec_status_display_label(
        filtered,
        line_width=runtime.terminal_width,
    ))


def _set_user_shell_status(
    runtime: "ProcessRuntimePort",
    snapshot: typing.Any,
    *,
    excluded_session_id: str = ""
) -> None:
    """更新手动 Shell 的后台摘要。"""
    filtered = _without_running_session(
        snapshot,
        excluded_session_id,
        runtime=runtime,
    )

    runtime.set_user_shell_status_label(
        exec_status_display_label(filtered),
    )


def _set_background_shell_status(
    runtime: "ProcessRuntimePort",
    snapshot: typing.Any,
    *,
    excluded_session_id: str = ""
) -> None:
    """更新全部后台 Shell 的摘要。"""
    filtered = _without_running_session(
        snapshot,
        excluded_session_id,
        runtime=runtime,
    )

    runtime.set_background_shell_status_label(
        exec_status_display_label(filtered),
    )


def _without_running_session(
    snapshot: typing.Any,
    session_id: str,
    *,
    runtime: "ProcessRuntimePort"
) -> dict[str, typing.Any]:
    """返回按来源和当前会话过滤后的后台进程快照。"""
    current = dict(snapshot) if isinstance(snapshot, dict) else {}
    excluded = str(session_id or "").strip()
    background_ids = frozenset(runtime.background_process_session_ids)
    inline_ids = frozenset(runtime.inline_process_session_ids)

    items = [
        item
        for item in _running_items(current)
        if not excluded
           or str(item.get("session_id") or "").strip() != excluded
        if _is_background_session_item(
            item,
            inline_ids=inline_ids,
            background_ids=background_ids,
        )
    ]

    current["items"] = items
    current["count"] = len(items)
    current["background_items"] = items
    current["background_count"] = len(items)

    return current


def _is_background_session_item(
    item: dict[str, typing.Any],
    *,
    inline_ids: frozenset[str],
    background_ids: frozenset[str]
) -> bool:
    """判断单个会话是否属于当前 TUI 的后台终端投影。"""
    if item.get("background"):
        return True

    if str(item.get("origin") or "") != "tui_shell":
        return True

    session_id = str(item.get("session_id") or "").strip()
    if session_id in background_ids:
        return True
    if session_id in inline_ids:
        return False
    # 未出现在当前前台集合中的 tui_shell 会话属于后台投影。
    return True


async def manage_exec_sessions(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
) -> bool:
    """在主历史中追加一次后台命令快照，不打开详情面板。"""
    await append_exec_history_snapshot(runtime, host)
    return True


async def stop_all_exec_sessions(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
) -> None:
    """按终端归属并行停止，各自重新列举，不跨管理器传递标识。"""
    application = host.frontend.application
    application.emit(ApplicationView(
        type="tui.exec.stopping",
        renderable=fragment_block(
            TextSpan("• ", BODY_STYLE),
            TextSpan("Stopping all background terminals.", BRIGHT_STYLE),
        ),
    ))

    runtime.set_process_status_label("")
    runtime.set_user_shell_status_label("")
    runtime.set_background_shell_status_label("")

    async def stop_kernel() -> str:
        """仅报告内核未确认终止的任务。"""
        try:
            failures = await host.terminals.stop_all()
        except RuntimeError as error:
            return _inline_text(error)
        return f"Kernel terminals not stopped: {', '.join(failures)}" if failures else ""

    results = (
        (await stop_kernel(),) if runtime.context.remote
        else await asyncio.gather(stop_kernel(), _stop_host_sessions(runtime, host))
    )
    for detail in results:
        if detail:
            application.emit(ApplicationView(
                type="tui.exec.stop_failed",
                renderable=fragment_block(TextSpan(_inline_text(detail), BODY_STYLE)),
            ))


async def _stop_host_sessions(runtime: "ProcessRuntimePort", host: "TuiApplicationHost") -> str:
    """仅对当前工作区登记的宿主进程执行停止和完成通知抑制。"""
    coding = host.workspace_runtime.coding
    try:
        snapshot = await coding.running_exec_sessions()
    except (OSError, RuntimeError):
        return "Unable to read host background terminals"
    sessions = _without_running_session(
        snapshot, runtime.inline_process_session_id, runtime=runtime,
    )["items"]

    session_ids = tuple(
        str(item.get("session_id") or "").strip()
        for item in sessions
        if str(item.get("session_id") or "").strip()
    )
    if not session_ids:
        return ""

    for session_id in session_ids:
        runtime.suppress_process_completion(session_id)
        runtime.cancel_background_session_task(session_id)

    try:
        result = await coding.stop_exec_sessions(session_ids=session_ids)
        failures = tuple(
            str(item["session_id"]) for item in _result_items(result, "failures") if item.get("session_id")
        )
    except (OSError, RuntimeError):
        failures = session_ids
    for session_id in failures:
        runtime.consume_suppressed_process_completion(session_id)
    return f"Host terminals not stopped: {', '.join(failures)}" if failures else ""


def render_no_background_terminals(
    application: ApplicationSink,
    *,
    command: str | None = None
) -> None:
    """渲染当前没有后台终端的状态。"""
    block = _no_background_terminals_block(command=command)

    application.emit(ApplicationView(
        type="tui.exec.empty",
        renderable=block,
    ))


async def append_exec_stream_snapshot(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
) -> None:
    """在模型流式期间追加后台终端的近期输出摘要。"""
    await _append_exec_snapshot(runtime, host, mode="stream")


async def append_exec_history_snapshot(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
) -> None:
    """在主历史中追加一次稳定的后台终端快照。"""
    await _append_exec_snapshot(runtime, host, mode="history")


async def _append_exec_snapshot(
    runtime: "ProcessRuntimePort",
    host: "TuiApplicationHost",
    *,
    mode: ExecSnapshotMode,
) -> None:
    """读取后台会话并按指定表面提交一次摘要。"""
    try:
        try:
            kernel = [_kernel_snapshot(item) for item in await host.terminals.running()]
        except RuntimeError as error:
            kernel = [{"origin": "kernel", "command": "Listing failed", "ok": False, "reason": str(error)}]
        try:
            listing = {} if runtime.context.remote else await host.workspace_runtime.coding.running_exec_sessions()
        except (OSError, RuntimeError):
            listing = {"items": []}
            kernel.append({"origin": "host", "command": "Listing failed", "ok": False,
                           "reason": "Unable to read host background terminals"})
        excluded_session_id = runtime.inline_process_session_id
        sessions = _without_running_session(
            listing,
            excluded_session_id,
            runtime=runtime,
        )["items"]

        if not sessions and not kernel:
            block = _no_background_terminals_block(command="/ps")
        else:
            visible_limit = (
                PS_HISTORY_VISIBLE_PROCESSES
                if mode == "history"
                else PS_STREAM_VISIBLE_PROCESSES
            )
            visible_sessions = sessions[:max(0, visible_limit - len(kernel))]
            snapshots = await asyncio.gather(*(
                _load_exec_stream_snapshot(host, session)
                for session in visible_sessions
            ))
            block = exec_stream_snapshots_block(
                [*kernel[:visible_limit], *snapshots],
                omitted_count=max(0, len(sessions) + len(kernel) - visible_limit),
                terminal_width=runtime.terminal_width,
            )

    except Exception as exc:
        block = _exec_stream_snapshot_error_block(
            exc,
            terminal_width=runtime.terminal_width,
        )

    runtime.append_block(block, kind="operation")


def _kernel_snapshot(item: KernelTerminal) -> dict[str, str | bool | list[str]]:
    """内核只提供进程统计，不借用宿主输出或伪造等待状态。"""
    details = [f"Process {item.process_id}"]
    if item.os_pid is not None:
        details.append(f"PID {item.os_pid}")
    if item.cpu_percent is not None:
        details.append(f"CPU {item.cpu_percent:g}%")
    if item.rss_kb is not None:
        details.append(f"RSS {item.rss_kb} KB")
    details.append(item.cwd)
    return {"origin": "kernel", "command": item.command, "output_lines": [" · ".join(details)]}


async def _load_exec_stream_snapshot(
    host: "TuiApplicationHost",
    session: dict[str, typing.Any]
) -> dict[str, typing.Any]:
    """读取单个后台终端快照并保留列表中的摘要字段。"""
    session_id = str(session.get("session_id") or "").strip()

    try:
        snapshot = await (
            host.workspace_runtime.coding.exec_session_output_snapshot(
                session_id=session_id,
                max_output_chars=PS_OUTPUT_LIMIT,
            )
        )
    except Exception as exc:
        return {
            **session,
            "ok": False,
            "reason": _inline_text(exc) or type(exc).__name__,
        }

    if not isinstance(snapshot, dict):
        return {
            **session,
            "ok": False,
            "reason": "snapshot unavailable",
        }
    return {**session, **snapshot}


def exec_stream_snapshots_block(
    snapshots: typing.Sequence[dict[str, typing.Any]],
    *,
    omitted_count: int = 0,
    terminal_width: int | None = None,
) -> FragmentBlock:
    """生成流式或历史状态使用的后台终端摘要。"""
    width = _terminal_width(terminal_width)

    fragments: list[tuple[str, str]] = [
        ("class:prompt.command.slash", "/ps"),
        ("", "\n\n"),
        ("class:ps.title", "Background terminals"),
        ("", "\n\n"),
    ]

    rows: list[StyleAndTextTuples] = []

    for snapshot in snapshots:
        prefix = "  • [Kernel] " if snapshot.get("origin") == "kernel" else "  • [Host] "
        command = _clip_inline(
            snapshot.get("command") or "(unknown command)",
            width - get_cwidth(prefix),
        )
        rows.append([
            ("class:ps.stream", prefix),
            ("class:ps.stream.command", command),
        ])

        if snapshot.get("ok") is False:
            output_lines = [
                _inline_text(snapshot.get("reason")) or "snapshot failed"
            ]
        else:
            output_lines = _panel_output_lines(
                snapshot,
                limit=PS_STREAM_OUTPUT_LINES,
            ) or ["(waiting for output)"]

        for index, line in enumerate(output_lines):
            prefix = "    ↳ " if index == 0 else "      "
            rows.append([(
                "class:ps.stream",
                f"{prefix}{_clip_inline(line, width - get_cwidth(prefix))}",
            )])

    if omitted_count > 0:
        rows.append([(
            "class:ps.stream",
            f"  … and {omitted_count} more running",
        )])

    for index, row in enumerate(rows):
        fragments.extend(row)
        if index < len(rows) - 1:
            fragments.append(("", "\n"))

    return FragmentBlock(tuple(fragments))


def _no_background_terminals_block(
    *,
    command: str | None
) -> FragmentBlock:
    """生成当前没有后台终端的状态块。"""
    fragments: list[tuple[str, str]] = []

    if command:
        fragments.extend([
            ("class:prompt.command.slash", command),
            ("", "\n\n"),
            ("class:ps.title", "Background terminals"),
            ("", "\n\n"),
        ])
    else:
        fragments.extend([
            ("class:ps.title", "Background terminals"),
            ("", "\n\n"),
        ])

    fragments.append((
        "class:ps.meta",
        "  • No background terminals running.",
    ))

    return FragmentBlock(tuple(fragments))


def _exec_stream_snapshot_error_block(
    error: BaseException,
    *,
    terminal_width: int,
) -> FragmentBlock:
    """生成后台终端快照读取失败状态块。"""
    detail = _clip_inline(error, max(1, terminal_width - 4))

    header = (
        ("class:prompt.command.slash", "/ps"),
        ("", "\n\n"),
        ("class:ps.title", "Background terminals"),
        ("", "\n\n"),
    )
    return FragmentBlock((*header, (
        "class:ps.stream", f"  • {detail or type(error).__name__}"
    )))


def exec_session_transcript_block(snapshot: typing.Any) -> FragmentBlock:
    """生成包含完整命令和已保留输出的进程记录块。"""
    current = snapshot if isinstance(snapshot, dict) else {}

    command = str(
        current.get("command")
        or current.get("session_id")
        or "command"
    ).strip()

    output = current.get("output")
    if output is None:
        raw_lines = current.get("output_lines")
        output = (
            "\n".join(str(line) for line in raw_lines)
            if isinstance(raw_lines, list)
            else ""
        )

    fragments: list[tuple[str, str]] = [
        ("class:prompt.command.slash", "$ "),
        ("class:prompt.command", command),
    ]

    output_text = str(output or "").strip("\n")
    if output_text:
        fragments.extend([
            ("", "\n"),
            ("class:ps.output", output_text),
        ])

    return FragmentBlock(tuple(fragments))


def exec_session_summary_block(
    snapshot: dict[str, typing.Any],
    *,
    terminal_width: int | None = None,
    terminal_capabilities: TerminalCapabilities = DEGRADED_TERMINAL_CAPABILITIES,
) -> FragmentBlock:
    """生成前台命令结束后的稳定摘要块。"""
    if snapshot.get("origin") == "tui_shell":
        return exec_session_user_shell_block(
            snapshot,
            terminal_width=terminal_width,
            terminal_capabilities=terminal_capabilities,
            running=False,
        )

    return command_summary_text(
        exec_session_command_summary(snapshot),
        terminal_width=terminal_width,
        line_prefix=_summary_line_prefix(snapshot),
        first_line_prefix=_summary_first_line_prefix(snapshot),
    )


def exec_session_detached_block(
    snapshot: dict[str, typing.Any],
    *,
    terminal_width: int | None = None,
    terminal_capabilities: TerminalCapabilities = DEGRADED_TERMINAL_CAPABILITIES,
) -> FragmentBlock:
    """生成命令转入后台后的稳定摘要块。"""
    if snapshot.get("origin") == "tui_shell":
        return exec_session_user_shell_block(
            snapshot,
            terminal_width=terminal_width,
            terminal_capabilities=terminal_capabilities,
            detached=True,
        )

    session_id = str(snapshot.get("session_id") or "").strip()

    summary = CommandSummary(
        kind=_session_kind(snapshot),
        command=str(snapshot.get("command") or session_id or "command"),
        suffix=f" · {session_id}",
        lines=tuple(exec_session_summary_lines(snapshot)),
    )

    return command_summary_text(
        summary,
        terminal_width=terminal_width,
        line_prefix=_summary_line_prefix(snapshot),
        first_line_prefix=_summary_first_line_prefix(snapshot),
    )


def exec_session_command_summary(snapshot: dict[str, typing.Any]) -> CommandSummary:
    """把 exec_command 快照转换为统一命令摘要。"""
    return CommandSummary(
        kind=_session_kind(snapshot),
        command=str(snapshot.get("command") or snapshot.get("session_id") or "exec_command"),
        suffix=_exec_session_status_suffix(snapshot),
        lines=tuple(exec_session_summary_lines(snapshot))
    )


def exec_session_summary_title_parts(
    snapshot: dict[str, typing.Any],
    *,
    terminal_width: int | None = None
) -> list[tuple[str, str]]:
    """返回 exec_command 摘要标题的分段样式。"""
    return command_summary_title_parts(
        exec_session_command_summary(snapshot),
        terminal_width=terminal_width
    )


def exec_session_summary_lines(
    snapshot: dict[str, typing.Any],
    *,
    max_lines: int = PS_VISIBLE_OUTPUT_LINES
) -> list[str]:
    """返回 exec_command 摘要输出行。"""
    limit = max(1, int(max_lines or PS_VISIBLE_OUTPUT_LINES))

    display = [
        _clip_inline(line, 160)
        for line in _panel_output_lines(snapshot, limit=limit)
    ]
    if display:
        return display[-limit:]

    exit_code = snapshot.get("exit_code")
    if exit_code not in (None, 0):
        return [
            f"{_session_kind(snapshot)} exited with code {int(exit_code or 0)}"
        ]

    return ["(no output)"]


def _running_items(snapshot: typing.Any) -> list[dict[str, typing.Any]]:
    """从运行中会话快照提取可选项。"""
    if not isinstance(snapshot, dict):
        return []

    raw_items = snapshot.get("items")
    if not isinstance(raw_items, list):
        return []

    return [item for item in raw_items if isinstance(item, dict)]


def _result_items(
    result: typing.Any,
    key: str
) -> list[dict[str, typing.Any]]:
    """从批量操作结果提取结构化项目。"""
    if not isinstance(result, dict):
        return []

    items = result.get(key)

    if not isinstance(items, list):
        return []

    return [item for item in items if isinstance(item, dict)]


def _completion_status_label(snapshot: dict[str, typing.Any]) -> str:
    """生成后台进程完成后使用的单行状态。"""
    command = _inline_text(
        snapshot.get("command") or snapshot.get("session_id") or "command"
    )
    return f"{command} {_completion_state(snapshot)}"


def _completion_state(snapshot: dict[str, typing.Any]) -> str:
    """返回进程退出状态对应的简短展示名称。"""
    state = project_shell_receipt(snapshot, running=False).state
    return {
        ShellCellState.SUCCEEDED: "completed",
        ShellCellState.FAILED: "failed",
        ShellCellState.INTERRUPTED: "interrupted",
        ShellCellState.TIMED_OUT: "timed out",
        ShellCellState.UNKNOWN: "exit unknown",
    }.get(state, "exit unknown")


def _session_kind(snapshot: dict[str, typing.Any]) -> str:
    """返回会话来源对应的展示名称。"""
    return "Shell" if snapshot.get("origin") == "tui_shell" else "Exec"


def _summary_first_line_prefix(snapshot: dict[str, typing.Any]) -> str:
    """返回会话摘要首行的层级前缀。"""
    return "  └ " if snapshot.get("origin") == "tui_shell" else "  "


def _summary_line_prefix(snapshot: dict[str, typing.Any]) -> str:
    """返回会话摘要后续行的层级前缀。"""
    return "    " if snapshot.get("origin") == "tui_shell" else "  "


def _exec_session_status_suffix(snapshot: dict[str, typing.Any]) -> str:
    """返回 exec_command 摘要标题状态后缀。"""
    exit_code = snapshot.get("exit_code")

    if exit_code not in (None, 0):
        return f" · exit {int(exit_code or 0)}"
    if str(snapshot.get("status") or "").strip() not in {"", "exited"}:
        return f" · {snapshot.get('status')}"

    return ""


def _panel_output_lines(
    snapshot: dict[str, typing.Any],
    *,
    limit: int
) -> list[str]:
    """提取面板需要展示的输出行。"""
    raw_lines = snapshot.get("output_lines")

    lines = (
        [str(line) for line in raw_lines if str(line).strip()]
        if isinstance(raw_lines, list)
        else []
    )

    if not lines:
        output = str(snapshot.get("output") or "")
        lines = [line for line in output.splitlines() if line.strip()]

    return lines[-max(1, int(limit or 1)):]


def _terminal_width(terminal_width: int | None = None) -> int:
    """返回当前终端宽度。"""
    if isinstance(terminal_width, int) and terminal_width > 0:
        return terminal_width
    return shutil.get_terminal_size(fallback=(100, 24)).columns


def _clip_inline(value: typing.Any, limit: int) -> str:
    """裁剪单行文本。"""
    return clip_text(_inline_text(value), width=max(1, int(limit or 1)))


def _inline_text(value: typing.Any) -> str:
    """把任意值整理为单行展示文本。"""
    return " ".join(sanitize_terminal_text(value).split())


if __name__ == '__main__':
    pass
