import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import Mock

import pytest
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from agent.domain.mcp_elicitation import (
    ElicitationField,
    ElicitationRequest,
    ElicitationResponse,
    McpInvocation,
)
from frontends.tui.contracts.menu import (
    MenuOption,
    MenuRequest,
)
from frontends.tui.core import runtime as runtime_module
from frontends.tui.core.interrupt import InterruptDisposition
from frontends.tui.core.runtime import TuiRuntime

pytestmark = pytest.mark.anyio
CHOICE = ElicitationField("q", "Choose", "", "string", False, choices=(("A", "A"), ("B", "B")))
TEXT = ElicitationField("text", "Explain", "", "string", False)


async def _until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.005)


@asynccontextmanager
async def _present(*fields, blocking=True, origin="user_input"):
    request = ElicitationRequest(
        "input", "local", McpInvocation("s", "t", "c", "root"), "Details",
        fields=fields, origin=origin, is_blocking=blocking,
    )
    with create_pipe_input() as terminal:
        runtime = TuiRuntime(input_obj=terminal, output_obj=DummyOutput())
        interrupt = Mock(return_value=InterruptDisposition.CONSUMED)
        runtime.set_execution_active(True)
        runtime.bind_interrupt_handler(interrupt)
        await runtime.open()
        task = asyncio.create_task(runtime.present_elicitation(request))
        try:
            await _until(lambda: runtime.screen.menu.active)
            yield runtime.screen.menu, terminal, task, interrupt
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await runtime.close()


@pytest.mark.parametrize("key", ["\x1b", "\x03"])
async def test_question_explicit_interrupt_stops_turn_even_before_last_page(key):
    async with _present(CHOICE, TEXT) as (menu, terminal, task, interrupt):
        terminal.send_text(key)
        assert await asyncio.wait_for(task, 3) == ElicitationResponse("cancel")
        interrupt.assert_called_once_with()
        assert not menu.active


async def test_freeform_ctrl_c_clears_text_before_interrupting():
    async with _present(TEXT) as (menu, terminal, task, interrupt):
        terminal.send_text("draft")
        await _until(lambda: menu.state.query == "draft")
        terminal.send_text("\x03")
        await _until(lambda: menu.state is not None and menu.state.query == "")
        interrupt.assert_not_called()
        assert not task.done()
        terminal.send_text("\x03")
        assert await asyncio.wait_for(task, 3) == ElicitationResponse("cancel")
        interrupt.assert_called_once_with()


async def test_nonblocking_question_countdown_and_timeout_do_not_interrupt(monkeypatch):
    monkeypatch.setattr(runtime_module, "_QUESTION_GRACE_SEC", 0.1)
    monkeypatch.setattr(runtime_module, "_QUESTION_COUNTDOWN_SEC", 0.2)
    async with _present(CHOICE, blocking=False) as (menu, _, task, interrupt):
        assert not menu.state.request.page.countdown
        await _until(lambda: menu.state.request.page.countdown == "auto-resolves in 1s")
        assert await asyncio.wait_for(task, 3) == ElicitationResponse("decline")
        interrupt.assert_not_called()
        assert not menu.active


@pytest.mark.parametrize("action", ["key", "paste", "cover"])
async def test_nonblocking_question_stops_counting_after_interaction_or_cover(monkeypatch, action):
    monkeypatch.setattr(runtime_module, "_QUESTION_GRACE_SEC", 0)
    monkeypatch.setattr(runtime_module, "_QUESTION_COUNTDOWN_SEC", 0.2)
    async with _present(CHOICE, blocking=False) as (menu, terminal, task, interrupt):
        state = menu.state
        assert state.request.page.countdown == "auto-resolves in 1s"
        if action == "cover":
            menu.push(MenuRequest("Cover", options=(MenuOption("ok", "OK"),)))
        else:
            terminal.send_text("j" if action == "key" else "\x1b[200~note\x1b[201~")
            await _until(lambda: state.request.page.interacted)
            assert not state.request.page.countdown
        done, _ = await asyncio.wait((task,), timeout=0.3)
        assert not done
        if action == "cover":
            assert menu.state.request.title == "Cover"
            menu.cancel()
        assert menu.state is state and not state.request.page.countdown
        menu.dismiss_view_by_id("mcp-elicitation")
        assert await asyncio.wait_for(task, 3) == ElicitationResponse("cancel")
        interrupt.assert_not_called()


async def test_switching_from_a_changed_answer_does_not_send_the_old_choice():
    async with _present(CHOICE, TEXT) as (menu, terminal, task, _):
        terminal.send_text(" \x1b[B")
        await _until(lambda: menu.state.selected == 1)
        assert not menu.state.request.page.answered
        terminal.send_text(" l")
        await _until(lambda: menu.state.request.title == "Question 2/2 (1 unanswered)")
        terminal.send_text("保留草稿\x10")
        await _until(lambda: menu.state.request.page.answered)
        assert menu.state.selected == 1
        terminal.send_text("kl")
        await _until(lambda: menu.state.query == "保留草稿")
        assert "2 unanswered" in menu.state.request.title
        terminal.send_text("\r")
        await _until(lambda: menu.state.request.page.confirmation)
        terminal.send_text("2")
        await _until(lambda: menu.state.selected == 1)
        terminal.send_text("1")
        await _until(lambda: menu.state.selected == 0)
        assert not task.done()
        terminal.send_text("\r")
        result = await asyncio.wait_for(task, 3)
        assert result.content == (("text", "保留草稿"),)


async def test_editing_keeps_selection_and_uncommitted_notes_across_questions():
    async with _present(CHOICE, TEXT) as (menu, terminal, task, _):
        terminal.send_text("\t前后\x1b[D\x1b[B中\x0e第二题\x10")
        await _until(lambda: menu.state.query == "前中后")
        assert menu.state.selected == 1 and menu.state.request.options
        assert not menu.state.request.page.answered
        terminal.send_text("\r")
        await _until(lambda: menu.state.query == "第二题")
        terminal.send_text("\r")
        result = await asyncio.wait_for(task, 3)
        assert result.content == (("q", "B"), ("text", "第二题"))
        assert result.notes == (("q", "前中后"),)


async def test_empty_editor_backspace_keeps_explicit_space_commit():
    async with _present(CHOICE, TEXT) as (menu, terminal, task, _):
        terminal.send_text(" \t\x7fl收到\r")
        result = await asyncio.wait_for(task, 3)
        assert result.content == (("q", "A"), ("text", "收到"))
        assert not result.notes


async def test_revisiting_notes_from_options_keeps_arrows_until_tab_then_discards_stale_answer():
    async with _present(CHOICE, replace(CHOICE, name="next")) as (menu, terminal, task, _):
        terminal.send_text("\t旧答案\r\x1b[D")
        await _until(lambda: menu.state.request.page.preview_notes)
        assert menu.state.request.page.answered and menu.state.query == "旧答案"
        terminal.send_text("\x1b[C")
        await _until(lambda: menu.state.request.compact_title == "Question 2/2")
        terminal.send_text("\x1b[D\t修订")
        await _until(lambda: menu.state.query == "旧答案修订")
        assert not menu.state.request.page.answered and not menu.state.request.page.preview_notes
        terminal.send_text("\x1b")
        await _until(lambda: not menu.state.query)
        terminal.send_text("\x1b[C\r")
        await _until(lambda: menu.state is not None and menu.state.request.page.confirmation)
        terminal.send_text("\r")
        result = await asyncio.wait_for(task, 3)
        assert result.content == (("next", "A"),)
        assert not result.notes


@pytest.mark.parametrize("clear", ["\x7f", "\x1b[3~"])
async def test_clear_and_reselect_do_not_auto_commit(clear):
    async with _present(CHOICE) as (menu, terminal, task, _):
        terminal.send_text(" " + clear + "\t")
        await _until(lambda: menu.state.request.page.selection_cleared)
        assert menu.selected_index() is None and not menu.state.request.page.answered
        terminal.send_text("\r")
        await _until(lambda: menu.state.request.page.confirmation)
        terminal.send_text("\x1b")
        await _until(lambda: menu.state is not None and menu.state.request.page.selection_cleared)
        terminal.send_text("\x1b[A\t\x7f")
        await _until(lambda: menu.selected_index() == 0 and menu.state.request.page.interacted)
        assert not menu.state.request.page.answered
        terminal.send_text("\r")
        assert (await asyncio.wait_for(task, 3)).content == (("q", "A"),)


async def test_manual_input_is_visible_before_submit_and_only_written_after_delivery():
    choice = replace(CHOICE, allow_other=True)
    with create_pipe_input() as terminal:
        runtime = TuiRuntime(input_obj=terminal, output_obj=DummyOutput())
        await runtime.open()
        try:
            request = ElicitationRequest(
                "input", "local", McpInvocation("s", "t", "c", "root"), "Details",
                fields=(choice, TEXT), origin="user_input",
            )
            task = asyncio.create_task(runtime.present_elicitation(request))
            menu = runtime.screen.menu
            await _until(lambda: menu.active)
            terminal.send_text("\x1b[A\r手填内容")
            await _until(lambda: menu.state.query == "手填内容")
            assert "手填内容" in "".join(part[1] for part in menu.surface_fragments_for_state(menu.state))
            terminal.send_text("\r自由题\r")
            result = await asyncio.wait_for(task, 3)
            before = len(runtime.document.blocks)
            assert result.on_sent is not None
            result.on_sent()
            assert len(runtime.document.blocks) == before + 1
            cell = runtime.document.blocks[-1]
            assert cell.kind == "operation"
            for block in (cell.display_block, cell.transcript_block, cell.display_renderer(44)):
                text = "".join(part[1] for part in block.fragments)
                assert "Questions 2/2 answered" in text
                assert "answer: None of the above" in text
                assert "note: 手填内容" in text and "answer: 自由题" in text
                assert "user_note:" not in text
        finally:
            await runtime.close()


async def test_confirmation_does_not_time_out_and_ctrl_c_interrupts(monkeypatch):
    monkeypatch.setattr(runtime_module, "_QUESTION_GRACE_SEC", 0)
    async with _present(TEXT, blocking=False) as (menu, terminal, task, interrupt):
        assert menu.state.request.page.countdown == "auto-resolves in 1m 00s"
        terminal.send_text("\r")
        await _until(lambda: menu.state is not None and menu.state.request.page.confirmation)
        assert not menu.state.request.page.countdown
        terminal.send_text("\x1b")
        await _until(lambda: menu.state is not None and not menu.state.request.page.confirmation)
        assert not menu.state.request.page.countdown
        terminal.send_text("\r")
        await _until(lambda: menu.state is not None and menu.state.request.page.confirmation)
        terminal.send_text("\x03")
        assert await asyncio.wait_for(task, 3) == ElicitationResponse("cancel")
        interrupt.assert_called_once_with()


async def test_typed_action_names_are_regular_freeform_answers():
    second = ElicitationField("more", "More", "", "string", False)
    async with _present(TEXT, second, blocking=False) as (_, terminal, task, interrupt):
        terminal.send_text("interrupt\rtimeout\r")
        assert await asyncio.wait_for(task, 3) == ElicitationResponse(
            "accept", (("text", "interrupt"), ("more", "timeout")),
        )
        interrupt.assert_not_called()


async def test_form_cancel_and_passive_question_dismissal_leave_turn_running(monkeypatch):
    monkeypatch.setattr(runtime_module, "_QUESTION_GRACE_SEC", 0)
    async with _present(TEXT, origin="mcp", blocking=False) as (_, terminal, task, interrupt):
        terminal.send_text("\x1b")
        assert await asyncio.wait_for(task, 3) == ElicitationResponse("cancel")
        interrupt.assert_not_called()
    async with _present(CHOICE) as (menu, _, task, interrupt):
        assert not menu.state.request.page.countdown
        menu.dismiss_view_by_id("mcp-elicitation")
        assert await asyncio.wait_for(task, 3) == ElicitationResponse("cancel")
        interrupt.assert_not_called()
