import argparse
import asyncio
import sys
import typing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from prompt_toolkit.application import Application

from agent.domain.policies import preset_permissions
from tests.fixtures.approval import build_approval_view
from agent.application.views.builders.tools import build_generic_tool_result_view
from agent.application.views.builders.tools import build_native_tool_result_view
from agent.application.views.builders.tools import build_tool_start_view
from agent.protocol.json_value import ThawedJsonValue
from agent.harness.process_lifecycle import ProcessLifecycle
from agent.ports import OutputSurfaceContext
from agent.ports import ModelWaitRequested
from agent.ports import AssistantBuffered
from agent.ports import AssistantSegmentCompleted
from agent.ports import AssistantSettled
from agent.ports import AssistantTextDelta
from agent.ports import ResponseIdentity
from agent.ports import RecoveryChanged
from agent.ports import RetryChanged
from agent.ports import TerminalWaitCompleted
from agent.ports import TerminalWaitStarted
from agent.ports import ToolCompleted
from agent.ports import ToolStarted
from agent.ports import TurnTerminal
from frontends.interaction.contracts import PromptContext
from frontends.terminal.capabilities import detect_terminal_capabilities
from frontends.terminal.progress import create_terminal_progress
from frontends.tui.adapters.input import create_tui_input
from frontends.tui.adapters.session import create_tui_output_session
from frontends.tui.contracts.menu import (
    MenuEmptyAcceptAction,
    MenuRequest,
    MenuTextInputMode,
)
from frontends.tui.contracts.text import FragmentBlock
from frontends.tui.core.queued import TuiSubmission
from frontends.tui.core.interrupt import InterruptDisposition
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.features.processes import monitor_exec_status
from frontends.tui.features.permissions import choose_permissions_mode
from infrastructure.platform.process_sessions import (
    ProcessSessionManager,
    ProcessSessionSpec,
)
from observability import reset_sinks
from tests.pty.tui_scenario import ScenarioFacts


_SURFACE = OutputSurfaceContext(
    surface_id="surface-pty-render",
    cid="cid-pty-render",
    sid="sid-pty-render",
    turn_id="turn-pty-render",
    agent_id="root",
)


async def _wait_until(
    predicate: typing.Callable[[], bool],
    description: str,
    *,
    timeout: float = 10.0,
) -> None:
    """等待真实终端或父进程进入指定阶段。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if predicate():
            return None
        await asyncio.sleep(0.01)
    raise TimeoutError(f"timed out waiting for {description}")


async def _checkpoint(facts: ScenarioFacts, stage: str) -> None:
    """发布阶段事实并等待父进程完成 Screen 断言。"""
    facts.stage = stage
    facts.write()
    acknowledgment = facts.path.with_suffix(f".{stage}.ack")
    await _wait_until(
        acknowledgment.exists,
        f"parent acknowledgment for {stage}",
    )


def _submission(value: str) -> TuiSubmission:
    """创建具有稳定身份的布局测试消息。"""
    return TuiSubmission(
        value=value,
        editable_text=value,
        paste_store={},
        client_message_id=f"message-{value.lower().replace(' ', '-')}",
    )


def _document_text(runtime: TuiRuntime) -> str:
    """返回包含稳定块和活动块的当前完整记录文本。"""
    return "".join(
        text
        for _style, text in runtime.document.transcript_fragments(
            width=runtime.terminal_width,
        )
    )


def _record_document(facts: ScenarioFacts, runtime: TuiRuntime) -> None:
    """记录真实渲染对应的文档所有权与去重事实。"""
    text = _document_text(runtime)
    facts.set_detail("document_text", text)
    facts.set_detail(
        "block_kinds",
        [block.kind for block in runtime.document.blocks],
    )
    facts.set_detail("active_kind", runtime.document.active_kind or "")
    facts.set_detail("scrollback_lines", runtime.document.scrollback_line_count)
    facts.set_detail("terminal_width", runtime.terminal_width)
    facts.set_detail("terminal_height", runtime.terminal_height)


def _patch_payload() -> dict[str, ThawedJsonValue]:
    """返回同时驱动结构化工具与 diff 重排的稳定补丁事实。"""
    return {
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
                "old_content": "old value\n",
                "new_content": "new value with a longer rendered line\n",
                "source_path": None,
                "hunks": [{
                    "lines": [
                        {
                            "kind": "remove",
                            "text": "old value",
                            "old_line": 1,
                            "new_line": None,
                        },
                        {
                            "kind": "add",
                            "text": "new value with a longer rendered line",
                            "old_line": None,
                            "new_line": 1,
                        },
                    ],
                }],
            }],
        },
    }


async def _run_process_completion(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """通过真实子进程和后台观察器验证等待与独立完成上屏。"""
    manager = ProcessSessionManager()
    lifecycle = ProcessLifecycle()
    host = SimpleNamespace(
        lifecycle=lifecycle,
        terminals=SimpleNamespace(running=AsyncMock(return_value=())),
        conversation=SimpleNamespace(cid=_SURFACE.cid, sid=_SURFACE.sid),
        workspace_runtime=SimpleNamespace(coding=SimpleNamespace(
            running_exec_sessions=manager.running_snapshot,
            exec_session_snapshots=manager.execution_snapshots,
            wait_exec_sessions_update=manager.wait_for_change,
        )),
    )
    monitor = asyncio.create_task(monitor_exec_status(runtime, host))
    try:
        session = await manager.start(ProcessSessionSpec(
            command="PTY background command",
            args=(
                sys.executable, "-u", "-c",
                "import sys; print('PTY OUTPUT first', flush=True); "
                "sys.stdin.readline(); print('PTY OUTPUT last', flush=True)",
            ),
            cwd=str(facts.path.parent), display_cwd=str(facts.path.parent),
            runtime={}, origin="tool", timeout_sec=30, idle_timeout_sec=30,
            owner_cid=_SURFACE.cid, owner_sid=_SURFACE.sid,
            owner_turn_id=_SURFACE.turn_id, call_id="exec-pty-original",
        ))
        await _wait_until(
            lambda: "background terminal" in runtime.screen.process_status.label,
            "background process status",
        )
        await _checkpoint(facts, "process_running")
        await manager.drain(session)
        await manager.apply(session, input_text="\n")
        await _wait_until(
            lambda: "PTY OUTPUT last" in _document_text(runtime),
            "independent process completion",
        )
        _record_document(facts, runtime)
        await _checkpoint(facts, "process_completed")
    finally:
        lifecycle.stop_event.set()
        await monitor
        await manager.close()


async def _run_first_frame(
    runtime: TuiRuntime,
    facts: ScenarioFacts,
) -> None:
    """冻结产品启动首帧供多尺寸 Screen golden 核对。"""
    _record_document(facts, runtime)
    await _checkpoint(facts, "first_frame")


async def _run_layout(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """组合正文、状态、队列和多行输入验证区域边界。"""
    runtime.append_submitted_query(
        "LAYOUT USER request with a line that must remain visible",
        "turn-layout",
    )
    runtime.append_block(
        FragmentBlock((("", "LAYOUT TRANSCRIPT response"),)),
        kind="assistant",
    )
    runtime.set_execution_active(True)
    runtime.defer_submission(_submission("LAYOUT QUEUED next turn"))
    runtime.track_pending_steer(_submission("LAYOUT PENDING steer"))
    runtime.set_process_status_label("LAYOUT STATUS one background process")
    runtime.replace_input_text("LAYOUT DRAFT first line\nsecond line\nthird line")
    runtime.invalidate()
    await asyncio.sleep(0.05)
    _record_document(facts, runtime)
    facts.set_detail("queued_active", runtime.submissions.queued_messages.active)
    facts.set_detail("pending_active", runtime.submissions.pending_steers.active)
    await _checkpoint(facts, "layout")


async def _run_stream_retry(
    runtime: TuiRuntime,
    facts: ScenarioFacts,
) -> None:
    """驱动流式正文、provider 重试与最终去重闭环。"""
    runtime.append_submitted_query("STREAM USER request", _SURFACE.turn_id)
    runtime.set_execution_active(True)
    runtime.begin_terminal_progress()
    session = create_tui_output_session(
        str(facts.path.with_suffix(".stream.log")),
        context=_SURFACE,
        animate=False,
        runtime=runtime,
    )
    await session.open()
    try:
        await session.control.append_assistant_delta(
            "STREAM OLD attempt line one\n"
            "STREAM OLD width marker 宽🙂é\n"
        )
        _record_document(facts, runtime)
        await _checkpoint(facts, "old_attempt")

        await session.control.append_assistant_delta(
            "STREAM TAIL https://example.test/a/very/long/path?value=1234567890\n"
            f"STREAM LONGWORD {'x' * 180}"
        )
        await session.control.settle_stream()
        await _wait_until(
            lambda: runtime.document.scrollback_line_count > 0,
            "stream scrollback projection",
        )
        _record_document(facts, runtime)
        await _checkpoint(facts, "stream_settled")

        await session.control.supersede_assistant_presentation()
        await session.activity.emit(RetryChanged(
            surface_id=_SURFACE.surface_id,
            turn_id=_SURFACE.turn_id,
            source="provider",
            state="started",
            presentation_epoch=1,
            round=1,
            attempt=2,
        ))
        _record_document(facts, runtime)
        await _checkpoint(facts, "retrying")

        await session.activity.emit(RetryChanged(
            surface_id=_SURFACE.surface_id,
            turn_id=_SURFACE.turn_id,
            source="provider",
            state="completed",
            presentation_epoch=1,
            round=1,
            attempt=2,
        ))
        await session.control.append_assistant_delta(
            "STREAM NEW regenerated answer\n"
        )
        await session.control.settle_stream()
        _record_document(facts, runtime)
        await _checkpoint(facts, "new_attempt")

        await session.control.prepare_external_output()
        await session.close(blink=False)
        runtime.end_terminal_progress()
        runtime.set_execution_active(False)
        _record_document(facts, runtime)
        document_text = _document_text(runtime)
        facts.set_detail("old_count", document_text.count("STREAM OLD attempt"))
        facts.set_detail("retry_count", document_text.count("Previous attempt"))
        facts.set_detail("new_count", document_text.count("STREAM NEW regenerated"))
        await _checkpoint(facts, "stream_final")
    finally:
        if session.is_open:
            await session.close(blink=False)
        runtime.end_terminal_progress()
        runtime.set_execution_active(False)


async def _run_operations(
    runtime: TuiRuntime,
    facts: ScenarioFacts,
) -> None:
    """驱动工具、审批、effect 与 shell 展示从活动态收敛到稳定块。"""
    runtime.append_submitted_query("OPERATIONS USER request", _SURFACE.turn_id)
    runtime.set_execution_active(True)
    session = create_tui_output_session(
        str(facts.path.with_suffix(".operations.log")),
        context=_SURFACE,
        animate=False,
        runtime=runtime,
    )
    await session.open()
    try:
        await session.activity.emit(ToolStarted(
            surface_id=_SURFACE.surface_id,
            turn_id=_SURFACE.turn_id,
            tool_id="tool-1",
            tool_kind="client",
            name="exec_command",
        ))
        await _checkpoint(facts, "tool_active")

        await session.presentation.emit(build_tool_start_view(
            "exec_command",
            {"command": "echo PTY SHELL"},
            call_id="tool-1",
        ))
        await runtime.begin_approval_session()
        await session.presentation.emit(build_approval_view(
            {
                "tool": "exec_command",
                "arguments": {"command": "echo PTY SHELL"},
            },
            decision="accept",
        ))
        await runtime.end_approval_session()
        await _checkpoint(facts, "approval_settled")

        await session.activity.emit(TerminalWaitStarted(
            surface_id=_SURFACE.surface_id,
            turn_id=_SURFACE.turn_id,
            call_id="tool-1",
            session_id="shell-1",
            command="echo PTY SHELL",
        ))
        await _checkpoint(facts, "shell_waiting")
        await session.activity.emit(TerminalWaitCompleted(
            surface_id=_SURFACE.surface_id,
            turn_id=_SURFACE.turn_id,
            call_id="tool-1",
            session_id="shell-1",
            command="echo PTY SHELL",
        ))
        await session.presentation.emit(build_native_tool_result_view(
            "exec_command",
            {"command": "echo PTY SHELL"},
            ok=True,
            data={"command": "echo PTY SHELL", "output_lines": ["PTY SHELL DONE"]},
            cost_ms=12,
            call_id="tool-1",
        ))
        await session.presentation.emit(build_generic_tool_result_view(
            "effect.apply",
            "PTY EFFECT COMMITTED",
            ok=True,
            call_id="effect-1",
        ))
        await session.activity.emit(ToolCompleted(
            surface_id=_SURFACE.surface_id,
            turn_id=_SURFACE.turn_id,
            tool_id="tool-1",
            tool_kind="client",
            name="exec_command",
        ))
        await session.close(blink=False)
        runtime.set_execution_active(False)
        _record_document(facts, runtime)
        text = _document_text(runtime)
        facts.set_detail("shell_result_count", text.count("PTY SHELL DONE"))
        facts.set_detail("effect_result_count", text.count("PTY EFFECT COMMITTED"))
        await _checkpoint(facts, "operations_final")
    finally:
        if session.is_open:
            await session.close(blink=False)
        runtime.set_execution_active(False)


async def _run_resize(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """在活动 Markdown 下等待父进程 resize storm 并核对最终重排。"""
    runtime.append_submitted_query("RESIZE USER request", _SURFACE.turn_id)
    runtime.set_execution_active(True)
    session = create_tui_output_session(
        str(facts.path.with_suffix(".resize.log")),
        context=_SURFACE,
        animate=False,
        runtime=runtime,
    )
    await session.open()
    try:
        patch_arguments = {
            "patch": (
                "*** Begin Patch\n"
                "*** Update File: sample.py\n"
                "@@\n-old value\n+new value with a longer rendered line\n"
                "*** End Patch"
            ),
        }
        patch_payload = _patch_payload()
        await session.presentation.emit(build_tool_start_view(
            "apply_patch",
            patch_arguments,
            patch_preview=patch_payload,
            call_id="resize-patch",
        ))
        await session.presentation.emit(build_native_tool_result_view(
            "apply_patch",
            patch_arguments,
            ok=True,
            data=patch_payload,
            call_id="resize-patch",
        ))
        lines = [
            f"RESIZE ROW {index:02d} 中文宽度🙂 é "
            "https://example.test/no-space/abcdefghijklmnopqrstuvwxyz0123456789"
            for index in range(18)
        ]
        await session.control.append_assistant_delta("\n".join(lines))
        await session.control.settle_stream()
        _record_document(facts, runtime)
        await _checkpoint(facts, "resize_ready")
        expected_width = 51 if sys.platform == "win32" else 52
        await _wait_until(
            lambda: (
                runtime.terminal_width == expected_width
                and runtime.terminal_height == 14
            ),
            "final 52x14 terminal geometry",
        )
        await asyncio.sleep(0.25)
        _record_document(facts, runtime)
        facts.set_detail("row_zero_count", _document_text(runtime).count("RESIZE ROW 00"))
        facts.set_detail("row_last_count", _document_text(runtime).count("RESIZE ROW 17"))
        await _checkpoint(facts, "resize_final")
    finally:
        await session.close(blink=False)
        runtime.set_execution_active(False)


async def _run_overlay(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证 transcript 滚动与活动输出的跨尺寸状态。"""
    for index in range(36):
        runtime.append_block(
            FragmentBlock((("", f"OVERLAY ROW {index:02d} target-{index % 4}"),)),
            kind="assistant",
            raw_text=f"OVERLAY RAW {index:02d} target-{index % 4}",
        )
    runtime.invalidate()
    await _checkpoint(facts, "overlay_ready")
    await _wait_until(
        lambda: runtime.screen.transcript_overlay.active,
        "transcript overlay open",
    )
    initial_offset = runtime.screen.transcript_overlay.scroll_offset
    facts.set_detail("initial_offset", initial_offset)
    await _checkpoint(facts, "overlay_open")
    await _wait_until(
        lambda: runtime.screen.transcript_overlay.scroll_offset != initial_offset,
        "transcript overlay scroll",
    )
    scrolled_offset = runtime.screen.transcript_overlay.scroll_offset
    runtime.set_active_renderable(
        FragmentBlock((("", "OVERLAY LIVE target-2 update"),)),
        kind="assistant",
        raw_text="OVERLAY LIVE RAW target-2 update",
    )
    await asyncio.sleep(0.05)
    facts.set_detail("scrolled_offset", scrolled_offset)
    facts.set_detail(
        "live_offset",
        runtime.screen.transcript_overlay.scroll_offset,
    )
    await _checkpoint(facts, "overlay_live")
    await _wait_until(
        lambda: (
            runtime.terminal_width == (63 if sys.platform == "win32" else 64)
            and runtime.terminal_height == 16
        ),
        "transcript overlay at final geometry",
    )
    await asyncio.sleep(0.15)
    facts.set_detail("resized_offset", runtime.screen.transcript_overlay.scroll_offset)
    _record_document(facts, runtime)
    await _checkpoint(facts, "overlay_resized")
    await _wait_until(
        lambda: not runtime.screen.transcript_overlay.active,
        "transcript overlay close",
    )


async def _run_sync_failure(
    runtime: TuiRuntime,
    facts: ScenarioFacts,
    *,
    cancelled: bool,
) -> None:
    """在同步输出打开后注入取消或异常，验证生命周期恢复终端。"""
    if not runtime.screen.begin_synchronized_output():
        raise RuntimeError("PTY terminal did not accept synchronized output")
    await _checkpoint(facts, "sync_active")
    if cancelled:
        raise asyncio.CancelledError
    raise RuntimeError("injected PTY render failure")


async def _run_permissions_wrap(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证权限选项的说明折行、窄屏选中项和取消生命周期。"""
    task = asyncio.create_task(choose_permissions_mode(runtime, preset_permissions("full-access")))
    facts.set_detail("tty", {"stdin": sys.stdin.isatty(), "stdout": sys.stdout.isatty()})
    try:
        await _wait_until(lambda: runtime.screen.menu.active, "permissions menu")
        await _checkpoint(facts, "permissions_wide")
        for stage, columns, rows in (("medium", 80, 30), ("narrow", 40, 18)):
            expected_width = columns - 1 if sys.platform == "win32" else columns
            await _wait_until(
                lambda: runtime.viewport._reflowed_geometry == (expected_width, rows),
                f"permissions {stage} resize",
            )
            await _checkpoint(facts, f"permissions_{stage}")
        await _wait_until(
            lambda: (
                runtime.screen.menu.state is not None
                and runtime.screen.menu.state.request.options[runtime.screen.menu.state.selected].value == "approve-for-me"
            ),
            "permissions keyboard selection",
        )
        await _checkpoint(facts, "permissions_selected")
        assert await task is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _run_slash_wrap(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证命令补全在窄屏中按完整候选滚动并保留输入草稿。"""
    reader = asyncio.create_task(runtime.read_message(PromptContext(model="pty-model")))
    buffer = runtime.screen.input.buffer
    try:
        await _checkpoint(facts, "slash_ready")
        await _wait_until(lambda: buffer.text == "/m" and buffer.complete_state is not None, "slash completion")
        snapshot = runtime.input_model.token_menu_snapshot(buffer)
        assert snapshot is not None
        target = next(i for i, item in enumerate(snapshot.items) if item.display_text == "/mcp")
        state = buffer.complete_state
        assert state is not None
        steps = target + 1 if state.complete_index is None else (target - state.complete_index) % len(snapshot.items)
        facts.set_detail("mcp_steps", steps)
        await _checkpoint(facts, "slash_wide")
        await _wait_until(
            lambda: runtime.viewport._reflowed_geometry == (31 if sys.platform == "win32" else 32, 9),
            "slash completion resize",
        )
        await _checkpoint(facts, "slash_narrow")
        await _wait_until(
            lambda: (
                buffer.complete_state is not None
                and buffer.complete_state.current_completion is not None
                and buffer.complete_state.current_completion.display_text == "/mcp"
            ),
            "slash MCP selection",
        )
        await _checkpoint(facts, "slash_selected")
        await _wait_until(
            lambda: runtime.viewport._reflowed_geometry == (79 if sys.platform == "win32" else 80, 24),
            "slash completion expansion",
        )
        await _checkpoint(facts, "slash_expanded")
        await _wait_until(lambda: buffer.complete_state is None, "slash dismissal")
        assert buffer.text == "/m"
        await _checkpoint(facts, "slash_closed")
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


async def _run_menu_resize(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """在输入菜单中缩窄真实终端，验证重排不丢失输入或提前完成请求。"""
    text = "界面预览" * 55
    task = asyncio.create_task(runtime.select_menu(MenuRequest(
        title="RESIZE MENU FIELD",
        body=("Type: string",),
        text_input_mode=MenuTextInputMode.MULTILINE,
        text_input_max_rows=4,
        empty_accept_action=MenuEmptyAcceptAction.SUBMIT_QUERY,
        initial_query=text,
    )))
    try:
        await _wait_until(lambda: runtime.screen.menu.active, "input menu")
        await _checkpoint(facts, "menu_wide")
        expected_width = 43 if sys.platform == "win32" else 44
        await _wait_until(
            lambda: runtime.viewport._reflowed_geometry == (expected_width, 22),
            "menu resize transaction",
        )
        assert runtime.screen.menu.state.query == text and not task.done()
        await _checkpoint(facts, "menu_narrow")
        assert await asyncio.wait_for(task, 10) == text
        await _checkpoint(facts, "menu_done")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _run_idle_resize(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证首次打开和重新打开后，空闲输入界面无需按键即可随终端缩放。"""
    application = runtime.screen.application
    facts.set_detail("tty", {"stdin": sys.stdin.isatty(), "stdout": sys.stdout.isatty()})
    for stage, columns, rows in (("initial", 44, 18), ("reopened", 100, 28)):
        if stage == "reopened":
            await runtime.close()
            assert not application.is_running and not application._background_tasks
            await runtime.open()

        revision = application.render_counter
        facts.set_detail(f"{stage}_before_revision", revision)
        await _checkpoint(facts, f"{stage}_ready")
        width = columns - 1 if sys.platform == "win32" else columns
        await _wait_until(
            lambda: (
                application.render_counter > revision
                and runtime.viewport._reflowed_geometry == (width, rows)
            ),
            f"{stage} idle resize",
        )
        size = application.renderer._last_size
        assert size is not None and (size.columns, size.rows) == (width, rows)
        facts.set_detail(f"{stage}_after_revision", application.render_counter)
        facts.set_detail(f"{stage}_geometry", [size.columns, size.rows])
        await _checkpoint(facts, f"{stage}_resized")


async def _run_computer(runtime: TuiRuntime, facts: ScenarioFacts, *, animate: bool) -> None:
    """以真实终端时钟、输入和画布验收相邻桌面调用与中断收束。"""
    runtime.append_submitted_query("COMPUTER visual acceptance", _SURFACE.turn_id)
    runtime.set_execution_active(True)
    session = create_tui_output_session("", context=_SURFACE, runtime=runtime, animate=animate)
    await session.open()
    scope = {"surface_id": _SURFACE.surface_id, "turn_id": _SURFACE.turn_id}
    interrupted = asyncio.Event()

    def interrupt() -> InterruptDisposition:
        """记录真实 Ctrl-C 到达产品输入层后的中断请求。"""
        interrupted.set()
        return InterruptDisposition.CONSUMED

    runtime.bind_interrupt_handler(interrupt)
    reader = asyncio.create_task(runtime.read_message(PromptContext(model="pty-model")))
    try:
        for call_id, action in (("one", "observe"), ("two", "click")):
            await session.activity.emit(ToolStarted(**scope, tool_id=call_id, tool_kind="client", name="computer"))
            await session.presentation.emit(build_tool_start_view(
                "computer", {"action": action, "window": "private-window-reference", "screenshot": True}, call_id=call_id,
            ))
            await _checkpoint(facts, f"computer_{call_id}_running")
            if call_id == "one":
                await runtime.begin_approval_session()
                await _checkpoint(facts, "computer_approval")
                await runtime.end_approval_session()
            await session.presentation.emit(build_native_tool_result_view(
                "computer", {"action": action, "screenshot": True}, ok=call_id == "one",
                data={"image": {"width": 100, "height": 60}, "tree": {"nodes": [{"name": "COMPUTER FULL DETAIL"}]}} if call_id == "one" else {"error": "stale_observation"},
                call_id=call_id,
            ))
            await session.activity.emit(ToolCompleted(**scope, tool_id=call_id, tool_kind="client", name="computer"))
            await _checkpoint(facts, f"computer_{call_id}_completed")

        identity = ResponseIdentity(_SURFACE.turn_id, 1, 1, 1)
        await session.activity.emit(AssistantBuffered(**scope, identity=identity, item_id="computer-answer", phase="commentary"))
        await session.content.emit(AssistantTextDelta("COMPUTER result explained\n", identity, item_id="computer-answer", phase="commentary"))
        await session.control.settle_stream()
        _record_document(facts, runtime)
        await _checkpoint(facts, "computer_group_completed")
        await session.content.emit(AssistantSegmentCompleted(identity=identity, item_id="computer-answer", phase="commentary"))
        await session.activity.emit(AssistantSettled(**scope, identity=identity, item_id="computer-answer", phase="commentary"))

        await session.activity.emit(ToolStarted(**scope, tool_id="three", tool_kind="client", name="computer"))
        await session.presentation.emit(build_tool_start_view("computer", {"action": "type_text", "text": "HIDDEN INPUT"}, call_id="three"))
        await _checkpoint(facts, "computer_interrupt_ready")
        await asyncio.wait_for(interrupted.wait(), timeout=10)
        await session.activity.emit(TurnTerminal(**scope, status="interrupted"))
        await session.close()
        _record_document(facts, runtime)
        facts.set_detail("tty", {"stdin": sys.stdin.isatty(), "stdout": sys.stdout.isatty()})
        await _checkpoint(facts, "computer_interrupted")
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        runtime.bind_interrupt_handler(None)
        await session.close()
        runtime.end_terminal_progress()
        runtime.set_execution_active(False)


async def _run_tool_calls(runtime: TuiRuntime, facts: ScenarioFacts, *, animate: bool) -> None:
    """在真实 TTY 中观察普通工具原位结果、审批、模型等待和中断交接。"""
    runtime.append_submitted_query("TOOL visual acceptance", _SURFACE.turn_id)
    runtime.set_execution_active(True)
    session = create_tui_output_session("", context=_SURFACE, runtime=runtime, animate=animate)
    await session.open()
    scope = {"surface_id": _SURFACE.surface_id, "turn_id": _SURFACE.turn_id}
    interrupted = asyncio.Event()

    def interrupt() -> InterruptDisposition:
        """记录产品输入层收到的真实中断按键。"""
        interrupted.set()
        return InterruptDisposition.CONSUMED

    runtime.bind_interrupt_handler(interrupt)
    reader = asyncio.create_task(runtime.read_message(PromptContext(model="pty-model")))
    try:
        for call_id, status, result in (
            ("one", "completed", ""),
            ("two", "failed", "Service unavailable"),
            ("three", "cancelled", "Cancelled by user"),
        ):
            await session.activity.emit(ToolStarted(**scope, tool_id=call_id, tool_kind="client", name="remote_tool"))
            await session.presentation.emit(build_tool_start_view("remote_tool", {"query": call_id}, call_id=call_id))
            await _checkpoint(facts, f"tool_{call_id}_running")
            if call_id == "one":
                await runtime.begin_approval_session()
                await _checkpoint(facts, "tool_approval")
                await runtime.end_approval_session()
            await session.presentation.emit(build_generic_tool_result_view(
                "remote_tool", result, ok=status == "completed", call_id=call_id,
                arguments={"query": call_id}, status=status,
            ))
            await _checkpoint(facts, f"tool_{call_id}_completed")
            await session.activity.emit_batch((
                ToolCompleted(**scope, tool_id=call_id, tool_kind="client", name="remote_tool"),
                ModelWaitRequested(**scope, revision=int({"one": 1, "two": 2, "three": 3}[call_id]), reason="tool_result"),
            ))
            if call_id == "one":
                await _checkpoint(facts, "tool_model_wait")
                identity = ResponseIdentity(_SURFACE.turn_id, 1, 1, 1)
                await session.activity.emit(AssistantBuffered(**scope, identity=identity, item_id="tool-answer", phase="commentary"))
                await session.content.emit(AssistantTextDelta("TOOL result explained\n", identity, item_id="tool-answer", phase="commentary"))
                await session.control.settle_stream()
                await _checkpoint(facts, "tool_body")
                await session.content.emit(AssistantSegmentCompleted(identity=identity, item_id="tool-answer", phase="commentary"))
                await session.activity.emit(AssistantSettled(**scope, identity=identity, item_id="tool-answer", phase="commentary"))
        await session.activity.emit(ToolStarted(**scope, tool_id="four", tool_kind="client", name="remote_tool"))
        await session.presentation.emit(build_tool_start_view("remote_tool", {"query": "four"}, call_id="four"))
        await _checkpoint(facts, "tool_interrupt_ready")
        await asyncio.wait_for(interrupted.wait(), timeout=10)
        await session.activity.emit(TurnTerminal(**scope, status="interrupted"))
        await session.close()
        _record_document(facts, runtime)
        facts.set_detail("tty", {"stdin": sys.stdin.isatty(), "stdout": sys.stdout.isatty()})
        await _checkpoint(facts, "tool_interrupted")
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        runtime.bind_interrupt_handler(None)
        await session.close()
        runtime.end_terminal_progress()
        runtime.set_execution_active(False)


async def _run_handoffs(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """连续记录真实 renderer 帧，覆盖工具身份、审批、恢复、正文与中断交接。"""
    runtime.append_submitted_query("HANDOFF visual acceptance", _SURFACE.turn_id)
    runtime.set_execution_active(True)
    session = create_tui_output_session("", context=_SURFACE, runtime=runtime)
    await session.open()
    scope = {"surface_id": _SURFACE.surface_id, "turn_id": _SURFACE.turn_id}
    frames: list[ThawedJsonValue] = []
    stage = ["initial"]
    interrupted = asyncio.Event()

    def capture(application: Application[None]) -> None:
        """保存每次真实终端提交的文字，包含阶段间过渡帧。"""
        screen = application.renderer.last_rendered_screen
        lines = ["".join(cells[column].char for column in sorted(cells)).rstrip()
                 for _, cells in sorted(screen.data_buffer.items())]
        frames.append({"stage": stage[0], "revision": application.render_counter, "text": "\n".join(lines)})
        size = application.renderer._last_size
        if size is not None and not runtime.viewport._scrollback_reflow_pending():
            geometry = [size.columns, size.rows]
            if (
                runtime.viewport._reflowed_geometry == (size.columns, size.rows)
                and facts.details.get("settled_geometry") != geometry
            ):
                facts.set_detail("settled_geometry", geometry)
                facts.write()

    async def checkpoint(name: str) -> None:
        """为父进程标记可观察阶段，持续收集等候期间的动画帧。"""
        stage[0] = name
        previous_render = runtime.screen.application.render_counter
        runtime.invalidate()
        await _wait_until(lambda: runtime.screen.application.render_counter > previous_render, "stage render")
        _record_document(facts, runtime)
        facts.set_detail("display_blocks", [
            {"stable_id": block.stable_id, "text": "".join(text for _, text in block.display_block.fragments)}
            for block in runtime.document.blocks
        ])
        await _checkpoint(facts, name)

    def interrupt() -> InterruptDisposition:
        """接收真实终端的取消按键。"""
        interrupted.set()
        return InterruptDisposition.CONSUMED

    runtime.screen.application.after_render += capture
    runtime.bind_interrupt_handler(interrupt)
    reader = asyncio.create_task(runtime.read_message(PromptContext(model="pty-model")))
    try:
        await session.activity.emit(ToolStarted(**scope, tool_id="earlier-desktop", tool_kind="client", name="computer"))
        earlier_desktop = build_tool_start_view("computer", {"action": "observe"}, call_id="earlier-desktop")
        await session.presentation.emit(earlier_desktop)
        await session.activity.emit(ToolStarted(**scope, tool_id="one", tool_kind="client", name="remote_tool"))
        await session.presentation.emit(build_tool_start_view("remote_tool", {"query": "one"}, call_id="one"))
        await checkpoint("handoff_tool")
        desktop_result = build_native_tool_result_view("computer", {"action": "observe"}, ok=True, data={"image": {}}, call_id="earlier-desktop")
        await session.presentation.emit(desktop_result)
        await session.activity.emit(ToolCompleted(**scope, tool_id="earlier-desktop", tool_kind="client", name="computer"))
        await session.presentation.emit(earlier_desktop)
        await session.presentation.emit(desktop_result)
        await checkpoint("handoff_late_computer")
        await session.activity.emit(RetryChanged(**scope, source="transport", state="started", presentation_epoch=1, round=1, attempt=1))
        await checkpoint("handoff_retry")
        await runtime.begin_approval_session()
        await checkpoint("handoff_approval")
        await runtime.end_approval_session()
        await checkpoint("handoff_retry_restored")
        await session.activity.emit(RecoveryChanged(**scope, mode="replaying", event_seq=1))
        await session.activity.emit(RetryChanged(**scope, source="transport", state="completed", presentation_epoch=1, round=1, attempt=1))
        await checkpoint("handoff_recovery")
        await session.activity.emit(RecoveryChanged(**scope, mode="caught_up", event_seq=2))
        await _wait_until(lambda: runtime.activity._turn_surface_indicator == "tool", "recovered tool animation")
        await checkpoint("handoff_resumed")
        await session.presentation.emit(build_generic_tool_result_view("remote_tool", "FIRST RESULT", ok=True, call_id="one"))
        await session.activity.emit_batch((
            ToolCompleted(**scope, tool_id="one", tool_kind="client", name="remote_tool"),
            ModelWaitRequested(**scope, revision=1, reason="tool_result"),
        ))
        await session.activity.emit(ToolStarted(**scope, tool_id="two", tool_kind="client", name="remote_tool"))
        await checkpoint("handoff_same_name")
        await session.presentation.emit(build_tool_start_view("remote_tool", {"query": "two"}, call_id="two"))
        await checkpoint("handoff_resize")
        await session.presentation.emit(build_generic_tool_result_view("remote_tool", "SECOND RESULT", ok=True, call_id="two"))
        await session.activity.emit_batch((
            ToolCompleted(**scope, tool_id="two", tool_kind="client", name="remote_tool"),
            ModelWaitRequested(**scope, revision=2, reason="tool_result"),
        ))
        await session.activity.emit(ToolStarted(**scope, tool_id="earlier-tool", tool_kind="client", name="remote_tool"))
        earlier_tool = build_tool_start_view("remote_tool", {"query": "backfill"}, call_id="earlier-tool")
        await session.presentation.emit(earlier_tool)
        await session.activity.emit(ToolStarted(**scope, tool_id="desktop", tool_kind="client", name="computer"))
        await checkpoint("handoff_computer_start")
        await session.presentation.emit(build_tool_start_view("computer", {"action": "observe"}, call_id="desktop"))
        tool_result = build_generic_tool_result_view("remote_tool", "BACKFILLED RESULT", ok=True, call_id="earlier-tool")
        await session.presentation.emit(tool_result)
        await session.activity.emit(ToolCompleted(**scope, tool_id="earlier-tool", tool_kind="client", name="remote_tool"))
        await session.presentation.emit(earlier_tool)
        await session.presentation.emit(tool_result)
        await checkpoint("handoff_late_generic")
        await session.presentation.emit(build_native_tool_result_view("computer", {"action": "observe"}, ok=True, data={"image": {}}, call_id="desktop"))
        await session.activity.emit_batch((
            ToolCompleted(**scope, tool_id="desktop", tool_kind="client", name="computer"),
            ModelWaitRequested(**scope, revision=3, reason="tool_result"),
        ))
        await checkpoint("handoff_reviewing")
        identity = ResponseIdentity(_SURFACE.turn_id, 1, 1, 1)
        await session.activity.emit(AssistantBuffered(**scope, identity=identity, item_id="answer", phase="commentary"))
        await session.content.emit(AssistantTextDelta("HANDOFF body after tools\n", identity, item_id="answer", phase="commentary"))
        await session.control.settle_stream()
        await checkpoint("handoff_body")
        await session.content.emit(AssistantSegmentCompleted(identity=identity, item_id="answer", phase="commentary"))
        await session.activity.emit(AssistantSettled(**scope, identity=identity, item_id="answer", phase="commentary"))
        await session.activity.emit(ToolStarted(**scope, tool_id="cancel", tool_kind="client", name="remote_tool"))
        await session.presentation.emit(build_tool_start_view("remote_tool", {"query": "cancel"}, call_id="cancel"))
        await runtime.begin_approval_session()
        await checkpoint("handoff_cancel_paused")
        await runtime.end_approval_session()
        await checkpoint("handoff_cancel_ready")
        await asyncio.wait_for(interrupted.wait(), timeout=10)
        stage[0] = "handoff_terminal"
        await session.activity.emit(TurnTerminal(**scope, status="interrupted"))
        await session.close()
        await session.presentation.emit(build_tool_start_view("computer", {"action": "click"}, call_id="late"))
        await session.presentation.emit(build_generic_tool_result_view("remote_tool", "LATE RESULT", ok=True, call_id="cancel"))
        await checkpoint("handoff_terminal")
        facts.set_detail("frames", frames)
        facts.set_detail("tty", {"stdin": sys.stdin.isatty(), "stdout": sys.stdout.isatty()})
        _record_document(facts, runtime)
    finally:
        runtime.screen.application.after_render -= capture
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)
        runtime.bind_interrupt_handler(None)
        await session.close()
        runtime.end_terminal_progress()
        runtime.set_execution_active(False)


async def _run(scenario: str, facts_path: Path) -> None:
    """在原生终端中运行指定渲染与生命周期场景。"""
    reset_sinks()
    facts = ScenarioFacts(facts_path, scenario)
    capabilities = detect_terminal_capabilities(input_stream=sys.stdin, output_stream=sys.stdout)
    facts.set_detail("color_level", capabilities.color_support.effective_level.value)
    runtime = TuiRuntime(
        input_obj=create_tui_input(sys.stdin),
        terminal_progress=create_terminal_progress(sys.stdout),
        terminal_capabilities=capabilities,
    )
    runtime.set_prompt_context(PromptContext(
        model="pty-model",
        workspace_label="pty-workspace",
        permissions_label="test",
    ))
    await runtime.open()
    try:
        if scenario == "permissions_wrap":
            await _run_permissions_wrap(runtime, facts)
        elif scenario == "slash_wrap":
            await _run_slash_wrap(runtime, facts)
        elif scenario == "handoffs":
            await _run_handoffs(runtime, facts)
        elif scenario in {"tool_calls", "tool_calls_static"}:
            await _run_tool_calls(runtime, facts, animate=scenario == "tool_calls")
        elif scenario in {"computer", "computer_static"}:
            await _run_computer(runtime, facts, animate=scenario == "computer")
        elif scenario == "process_completion":
            await _run_process_completion(runtime, facts)
        elif scenario == "first_frame":
            await _run_first_frame(runtime, facts)
        elif scenario == "layout":
            await _run_layout(runtime, facts)
        elif scenario == "stream_retry":
            await _run_stream_retry(runtime, facts)
        elif scenario == "operations":
            await _run_operations(runtime, facts)
        elif scenario == "resize":
            await _run_resize(runtime, facts)
        elif scenario == "menu_resize":
            await _run_menu_resize(runtime, facts)
        elif scenario == "idle_resize":
            await _run_idle_resize(runtime, facts)
        elif scenario == "overlay":
            await _run_overlay(runtime, facts)
        elif scenario in {"sync_cancel", "sync_exception"}:
            await _run_sync_failure(
                runtime,
                facts,
                cancelled=scenario == "sync_cancel",
            )
        else:
            raise ValueError(f"unsupported PTY render scenario: {scenario}")
        facts.stage = "complete"
    finally:
        await runtime.close()
        facts.set_detail("application_running", runtime.screen.application.is_running)
        facts.set_detail("application_background_tasks", len(runtime.screen.application._background_tasks))
        facts.write()


def main() -> int:
    """解析真实 TUI 渲染场景入口。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario")
    parser.add_argument("facts", type=Path)
    arguments = parser.parse_args()
    asyncio.run(_run(arguments.scenario, arguments.facts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
