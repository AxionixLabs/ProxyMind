import asyncio
import base64
import json
import re
from dataclasses import replace
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from agent.adapters.protocol.native import NativeKernel
from agent.adapters.protocol.native_callbacks import (
    HostCallbacks,
    host_tools,
)
from agent.application.turns.context import ToolInvocation
from agent.application.turns.execution import TurnExecution
from agent.application.turns.run_result import RunResult
from agent.ports import (
    OutputSession,
    TurnSessionContextPort,
)
from agent.ports.desktop import (
    DesktopBounds,
    DesktopControl,
    DesktopError,
    DesktopImage,
    DesktopInput,
    DesktopInputResult,
    DesktopInvoke,
    DesktopObservation,
    DesktopScope,
    DesktopSessionPort,
    DesktopWindow,
    DesktopWindows,
    ListDesktopWindows,
)
from tests.fixtures.computer import computer_harness


def native_session() -> AsyncMock:
    session = AsyncMock(spec=DesktopSessionPort)
    session.end_activity.return_value = False
    bounds = DesktopBounds(-100, 20, 1, 1)
    session.list_windows.return_value = DesktopWindows((DesktopWindow("window", "fixture", 10, bounds, 1, False, True),), False)
    session.observe.return_value = DesktopObservation("window", "observation", "2026-11-05T00:00:00Z", bounds,
        1, "physical_screen_pixels", (), False, None, DesktopImage(1, 1, base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg=="), "image/png"), input_supported=True)
    return session


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["completed", "failed", "cancelled", "cleanup_error"])
async def test_native_turn_releases_desktop_before_next_turn(tmp_path: Path, status: str) -> None:
    native = native_session()
    replacement = native_session()
    factory = AsyncMock(side_effect=[native, replacement])
    if status == "cleanup_error":
        native.end_activity.side_effect = DesktopError("transport_closed", "disconnected")
    async with computer_harness(tmp_path, factory) as harness:
        context = replace(harness.turn, session_context=Mock(spec=TurnSessionContextPort, animate=False),
                          transcript_factory=Mock(), transcript_path=str(tmp_path / "turn.jsonl"))
        first = DesktopScope(context.sid, context.cwd, context.permissions, context.desktop_activity)

        def output(_, *, context, animate):
            return Mock(spec=OutputSession, context=context, open=AsyncMock(), close=AsyncMock(),
                        activity=AsyncMock(), content=AsyncMock(), presentation=AsyncMock())

        async def execute(*_):
            await harness.desktop.execute(first, ListDesktopWindows())
            if status == "failed":
                raise RuntimeError("model failed")
            if status == "cancelled":
                raise asyncio.CancelledError()
            return RunResult(status="completed")

        with patch.object(NativeKernel, "_execute", side_effect=execute):
            turn = NativeKernel(Mock(), Mock()).run(TurnExecution(context, "check"), {}, None, [], {}, output)
            if status == "cancelled":
                with pytest.raises(asyncio.CancelledError):
                    await turn
            else:
                assert (await turn).status == ("failed" if status == "failed" else "completed")
        assert first.activity.closed
        native.end_activity.assert_awaited_once()
        with pytest.raises(DesktopError, match="Desktop control ended"):
            await harness.desktop.execute(first, ListDesktopWindows())
        second = replace(first, activity=replace(context, turn_id="turn_next").desktop_activity)
        await harness.desktop.execute(second, ListDesktopWindows())
        assert factory.await_count == (2 if status == "cleanup_error" else 1)
        await second.activity.close()


@pytest.mark.anyio
async def test_only_repl_can_reach_computer_and_return_an_image_to_model(tmp_path: Path) -> None:
    native = native_session()
    factory = AsyncMock(return_value=native)
    async with computer_harness(tmp_path, factory) as harness:
        exported = host_tools(harness.runner.tools)
        assert set(exported) == {"cua_repl_js", "cua_repl_js_reset"}
        transcript = Mock()
        harness.runner.transcript = transcript
        host = HostCallbacks(harness.turn, exported, {}, None, harness.runner)
        denied = await host.answer("item/tool/call", {
            "tool": "computer", "arguments": {"action": "list_windows"}, "callId": "list",
        })
        assert not denied["success"]
        factory.assert_not_awaited()
        harness.interaction.present_approval.assert_not_awaited()
        code = """
            var rows = await computer.listWindows();
            var target = computer.window(rows[0].ref);
            var view = await target.observe({screenshot:true});
            await host.emitImage(view.result);
            console.log("observed");
        """
        reply = await host.answer("item/tool/call", {
            "tool": "cua_repl_js", "arguments": {"code": code}, "callId": "shot",
        })
        assert reply["success"], reply
        summary, image = reply["contentItems"]
        assert "observed" in summary["text"] and "observation" not in summary["text"]
        assert image["type"] == "inputImage" and image["imageUrl"].startswith("data:image/png;base64,")
        calls = transcript.append.call_args_list
        assert [call.args[0] for call in calls] == ["tool.started", "tool.completed"] * 2
        listed, observed = [call.kwargs["payload"] for call in calls[1::2]]
        assert listed["arguments"] == {"action": "list_windows"}
        assert observed["arguments"] == {"action": "observe"}
        assert observed["result"] == {"ok": True, "text": "", "data": {"image": {}}, "attachments": []}
        assert "fixture" not in json.dumps(listed)
        assert listed["call_id"] != observed["call_id"]
        assert harness.interaction.present_approval.await_count == 2
        native.observe.side_effect = DesktopError("user_interrupted", "Esc")
        failed = await host.answer("item/tool/call", {
            "tool": "cua_repl_js", "arguments": {"code": "await target.observe()"}, "callId": "stop",
        })
        assert not failed["success"] and harness.turn.desktop_activity.stopped
        assert transcript.append.call_args.args[0] == "tool.failed"
        assert transcript.append.call_args.kwargs["payload"]["result"]["data"] == {"error": "user_interrupted"}
        await harness.turn.desktop_activity.close()


@pytest.mark.anyio
async def test_js_computer_preserves_image_metadata_and_reset_scope(tmp_path: Path) -> None:
    native = native_session()
    factory = AsyncMock(return_value=native)
    async with computer_harness(tmp_path, factory) as harness:
        first = await harness.execute("""
            var listing = await host.tool('computer', {action:'list_windows'});
            var observed = await host.tool('computer', {action:'observe', window:listing.data.windows[0].window, screenshot:true});
            console.log(JSON.stringify(observed.data));
            await host.emitImage(observed);
        """, "call_observe")
        assert first.result.ok, first.result.text
        assert json.loads(first.result.fields["data"]["output"])["observation"] == "observation"
        assert first.result.fields["attachments"][0]["mime_type"] == "image/png"
        assert factory.await_count == 1
        assert harness.interaction.present_approval.await_count == 2
        requests = [call.args[0] for call in harness.interaction.present_approval.await_args_list]
        assert all(request.presentation.context.kind == "computer" for request in requests)
        assert len({request.key.call_id for request in requests}) == 2

        reset = await harness.execute("await host.tool('computer', {action:'reset'}); console.log(observed.data.observation);", "call_reset")
        assert reset.result.ok and reset.result.fields["data"]["output"] == "observation"
        native.close.assert_awaited_once()
        assert harness.interaction.present_approval.await_count == 2
        assert (await harness.execute("await host.tool('computer', {action:'list_windows'});", "call_after_reset")).result.ok
        assert factory.await_count == 2
    assert native.close.await_count == 2


@pytest.mark.anyio
@pytest.mark.parametrize("role", ["ControlType.Button", "AXButton"])
async def test_window_sdk_uses_native_approval_and_consumes_observation(tmp_path: Path, role: str) -> None:
    session = native_session()
    button = DesktopControl(0, -1, "保存", role, "", True, False, False,
                            DesktopBounds(0, 0, 1, 1), False, ("invoke",))
    session.observe.return_value = replace(session.observe.return_value, controls=(button,))
    session.input.return_value = DesktopInputResult(1, True, "unverifiable")
    async with computer_harness(tmp_path, AsyncMock(return_value=session)) as harness:
        observed = await harness.execute("""
            var windows = await computer.listWindows();
            var target = computer.window(windows[0].ref);
            var view = await target.observe({screenshot:true});
            var button = await view.getByRole("button",{name:"保存"});
            if (view.subtree().count !== 1 || button.fill || button.role !== "button") throw Error("capabilities");
            await host.emitImage(view.result);
        """, "call_sdk_observe")
        assert observed.result.ok, observed.result.text
        assert observed.result.fields["attachments"]
        clicked = await harness.execute("var r=await button.click(); console.log(r.delivery,r.effect)", "call_sdk_invoke")
        assert clicked.result.ok and clicked.result.fields["data"]["output"] == "submitted unverifiable"
        replay = await harness.execute("await view.click(0,0)", "call_sdk_replay")
        assert not replay.result.ok and "Stale" in replay.result.text
        session.observe.return_value = replace(
            session.observe.return_value, reference="updated", controls=(replace(button, name="已保存"),),
        )
        verified = await harness.execute(
            "nodeRepl.write((await target.verify({text:'已保存'})).effect)", "call_sdk_verify",
        )
        assert verified.result.ok and verified.result.fields["data"]["output"] == "confirmed"
        session.input.assert_awaited_once_with(DesktopInput("window", "observation", DesktopInvoke(0)))
        requests = [call.args[0].payload.get("arguments")["action"]
                    for call in harness.interaction.present_approval.await_args_list]
        assert requests == ["list_windows", "observe", "invoke", "observe"]


@pytest.mark.anyio
async def test_desktop_skill_examples_run_in_one_repl(tmp_path: Path, repository_root: Path) -> None:
    skill = repository_root / "schematic" / "skills" / "desktop" / "computer-use" / "SKILL.md"
    cells = re.findall(r"```js\n(.*?)\n```", skill.read_text(encoding="utf-8"), re.DOTALL)
    assert len(cells) == 4
    native = native_session()
    control = DesktopControl(0, -1, "保存", "AXButton", "", True, False, False,
                             DesktopBounds(0, 0, 1, 1), False, ("invoke",))
    before = replace(native.observe.return_value, controls=(control,))
    native.observe.side_effect = [before, replace(before, reference="next", controls=())]
    native.input.return_value = DesktopInputResult(1, True, "unverifiable")
    async with computer_harness(tmp_path, AsyncMock(return_value=native)) as harness:
        for index, code in enumerate(cells):
            if index == 1:
                code = "var i = 0;\n" + code
            response = await harness.execute(code, f"skill-step-{index}")
            assert response.result.ok, response.result.text
            if index in (1, 3):
                assert response.result.fields["attachments"]
        native.input.assert_awaited_once_with(DesktopInput("window", "observation", DesktopInvoke(0)))
        requests = [call.args[0].payload.get("arguments")["action"]
                    for call in harness.interaction.present_approval.await_args_list]
        assert requests == ["list_windows", "observe", "invoke", "observe"]


@pytest.mark.anyio
async def test_wait_for_delayed_calls_never_request_approval(tmp_path: Path) -> None:
    session = native_session()
    async with computer_harness(tmp_path, AsyncMock(return_value=session)) as harness:
        result = await harness.execute("""
            var pending;
            try {
                await computer.window("window").waitFor({get text() {
                    pending = new Promise(resolve => setTimeout(resolve, 10)).then(async () => {
                        try { await computer.current().activate() } catch {}
                        try { await host.tool("computer",{action:"activate", window:"window"}) } catch {}
                    });
                    return "invalid";
                }}, 1);
            } catch {}
            await pending;
            await computer.current().observe();
        """, "call_wait_delayed")
        assert result.result.ok, result.result.text
        session.activate.assert_not_awaited()
        assert session.observe.await_count == 2
        assert harness.interaction.present_approval.await_count == 2


@pytest.mark.anyio
async def test_window_sdk_turn_rotation_and_disabled_surface(tmp_path: Path) -> None:
    session = native_session()
    async with computer_harness(tmp_path / "enabled", AsyncMock(return_value=session)) as harness:
        first = await harness.execute("var saved = await computer.window('window').observe({screenshot:true})", "call_capture")
        assert first.result.ok, first.result.text
        await harness.turn.desktop_activity.close()
        harness.turn = replace(harness.turn, turn_id="turn_changed")
        stale = await harness.execute("await saved.type('stale')", "call_old_turn")
        assert not stale.result.ok and "turn ended" in stale.result.text
        session.input.assert_not_awaited()
        assert harness.interaction.present_approval.await_count == 1
    factory = AsyncMock()
    async with computer_harness(tmp_path / "disabled", factory, enabled=False) as harness:
        hidden = await harness.execute("console.log(typeof computer)", "call_hidden")
        assert hidden.result.ok and hidden.result.fields["data"]["output"] == "undefined"
        factory.assert_not_awaited()


@pytest.mark.anyio
async def test_private_desktop_api_requires_enabled_sdk(tmp_path: Path) -> None:
    factory = AsyncMock()
    async with computer_harness(tmp_path, factory, enabled=False) as harness:
        assert all(tool["name"] != "computer" for tool in harness.runner.tools)
        denied = await harness.execute("await host.tool('computer',{action:'list_windows'})", "raw")
        assert not denied.result.ok
        harness.interaction.present_approval.assert_not_awaited()
        factory.assert_not_awaited()


@pytest.mark.anyio
async def test_nested_move_records_only_action_and_status(tmp_path: Path) -> None:
    session = native_session()
    session.input.return_value = DesktopInputResult(1, True, "unverifiable")
    async with computer_harness(tmp_path, AsyncMock(return_value=session)) as harness:
        transcript = Mock()
        harness.runner.transcript = transcript
        result = await harness.execute("""
            var shot = await host.tool('computer', {action:'observe',window:'window',screenshot:true});
            await host.tool('computer', {action:'move',window:'window',observation:shot.data.observation,
                target:{x:0,y:0},duration_ms:1200});
        """, "move")
        assert result.result.ok, result.result.text
        session.input.assert_awaited_once()
        completed = transcript.append.call_args
        assert completed.args == ("tool.completed",)
        record = completed.kwargs["payload"]
        assert record["name"] == "computer" and record["ok"] is True
        assert record["arguments"] == {"action": "move"}
        assert record["result"]["data"] == {"effect": "unverifiable"}


@pytest.mark.anyio
async def test_window_sdk_declined_approval_never_reaches_driver(tmp_path: Path) -> None:
    factory = AsyncMock()
    async with computer_harness(tmp_path, factory, decision="decline") as harness:
        declined = await harness.execute("await computer.listWindows()", "call_sdk_denied")
        assert not declined.result.ok
        assert harness.interaction.present_approval.await_count == 1
        factory.assert_not_awaited()


@pytest.mark.anyio
async def test_sdk_and_nested_calls_share_escape_and_turn_cleanup(tmp_path: Path) -> None:
    session = native_session()
    async with computer_harness(tmp_path, AsyncMock(return_value=session)) as harness:
        assert (await harness.execute("await computer.listWindows()", "call_sdk")).result.ok
        session.list_windows.side_effect = DesktopError("input_stopped", "Esc")
        failed = await harness.execute("await host.tool('computer', {action:'list_windows'});", "call_escaped")
        assert not failed.result.ok
        assert not (await harness.execute("await computer.listWindows()", "call_blocked")).result.ok
        assert harness.interaction.present_approval.await_count == 2
        assert session.list_windows.await_count == 2
        session.end_activity.assert_not_called()
        await harness.turn.desktop_activity.close()
        session.end_activity.assert_awaited_once()
        session.close.assert_not_called()
        assert not replace(harness.turn, turn_id="turn_next").desktop_activity.stopped


@pytest.mark.anyio
@pytest.mark.parametrize("screenshot", [False, True])
async def test_js_observation_uses_same_data_path_with_or_without_image(tmp_path: Path, screenshot: bool) -> None:
    native = native_session()
    if not screenshot:
        native.observe.return_value = replace(native.observe.return_value, image=None)
    async with computer_harness(tmp_path, AsyncMock(return_value=native)) as harness:
        result = await harness.execute(f"""
            var listing = await host.tool('computer', {{action:'list_windows'}});
            var shot = await host.tool('computer', {{action:'observe', window:listing.data.windows[0].window,
                screenshot:{str(screenshot).lower()}}});
            console.log(JSON.stringify({{token:shot.data.observation, nodes:shot.data.tree.nodes,
                image:shot.data.image}}));
            if (shot.data.image) await host.emitImage(shot);
        """, "call_metadata")
        assert result.result.ok, result.result.text
        metadata = json.loads(result.result.fields["data"]["output"])
        assert metadata["token"] == "observation" and metadata["nodes"] == []
        assert (metadata["image"] is not None) == screenshot
        assert bool(result.result.fields.get("attachments")) == screenshot


@pytest.mark.anyio
async def test_js_input_failure_preserves_code_without_replay(tmp_path: Path) -> None:
    native = native_session()
    native.activate.side_effect = DesktopError("input_busy", "Windows reports virtual key 0x10 held; no input was submitted.")
    async with computer_harness(tmp_path, AsyncMock(return_value=native)) as harness:
        result = await harness.execute("""
            try { await host.tool('computer', {action:'activate',window:'window'}); }
            catch (error) { console.log(error.message); }
        """, "call_busy")
        assert result.result.ok
        assert "input_busy:" in result.result.fields["data"]["output"]
        assert "0x10" in result.result.fields["data"]["output"]
        native.activate.assert_awaited_once_with("window")
        native.input.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize(("enabled", "decision", "arguments"), [
    (False, "accept", "{action:'list_windows'}"),
    (True, "decline", "{action:'list_windows'}"),
    (True, "accept", "{action:'list_windows', extra:true}"),
])
async def test_nested_visibility_schema_and_denial_prevent_native_start(
    tmp_path: Path, enabled: bool, decision: str, arguments: str,
) -> None:
    factory = AsyncMock(return_value=native_session())
    async with computer_harness(tmp_path, factory, enabled=enabled, decision=decision) as harness:
        result = await harness.execute(f"await host.tool('computer', {arguments});", "call_denied")
        assert not result.result.ok
        factory.assert_not_called()
        assert harness.interaction.present_approval.await_count == (1 if decision == "decline" else 0)


@pytest.mark.anyio
async def test_cancelling_js_nested_observation_closes_native_once(tmp_path: Path) -> None:
    native = native_session()
    started = asyncio.Event()

    async def blocked() -> DesktopWindows:
        started.set()
        await asyncio.Future()
        return DesktopWindows((), False)

    native.list_windows.side_effect = blocked
    async with computer_harness(tmp_path, AsyncMock(return_value=native)) as harness:
        running = asyncio.create_task(harness.execute("await host.tool('computer', {action:'list_windows'});", "call_cancel"))
        try:
            await asyncio.wait_for(started.wait(), 10)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        finally:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
    native.list_windows.assert_awaited_once()
    native.close.assert_awaited_once()


@pytest.mark.anyio
async def test_approval_wait_does_not_consume_js_budget_and_cancel_retires_card(tmp_path: Path) -> None:
    factory = AsyncMock(return_value=native_session())
    async with computer_harness(tmp_path, factory) as harness:
        entered, release = asyncio.Event(), asyncio.Event()

        async def decide(request) -> str:
            entered.set()
            await release.wait()
            return "accept"

        harness.interaction.present_approval.side_effect = decide
        call = ToolInvocation(turn=harness.turn, name="cua_repl_js", call_id="call_wait_approval",
            arguments={"code": "await host.tool('computer', {action:'list_windows'});", "timeout_ms": 400})
        pending = asyncio.create_task(harness.runner.execute(call))
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.sleep(0.6)
        assert not pending.done()
        release.set()
        assert (await pending).result.ok

        entered.clear()
        release.clear()
        pending = asyncio.create_task(harness.execute("await host.tool('computer', {action:'list_windows'});", "call_cancel_approval"))
        await asyncio.wait_for(entered.wait(), 5)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert factory.await_count == 1
        assert harness.interaction.present_approval.await_count == 2
        assert harness.approvals.snapshot.unresolved_count == 0
