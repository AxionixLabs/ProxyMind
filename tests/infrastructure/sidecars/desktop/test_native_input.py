import asyncio
import base64
import ctypes
import io
import json
from pathlib import Path

import pytest
from PIL import Image

from agent.ports.desktop import (
    DesktopClick,
    DesktopDrag,
    DesktopError,
    DesktopInput,
    DesktopInvoke,
    DesktopKey,
    DesktopMove,
    DesktopPoint,
    DesktopScroll,
    DesktopSetValue,
    DesktopText,
)
from infrastructure.sidecars.desktop.session import create_desktop_session
from tests.infrastructure.sidecars.desktop.test_native_reliability import (
    ControlledWindow,
    controlled_window,
    find_fixture,
)


class _CursorPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _CursorInfo(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint), ("flags", ctypes.c_uint),
        ("cursor", ctypes.c_void_p), ("position", _CursorPoint),
    ]


def _cursor_shown_by_thread() -> bool:
    """读取当前输入队列的显示标志，透明系统方案仍可能处于显示状态。"""
    info = _CursorInfo()
    info.size = ctypes.sizeof(info)
    assert ctypes.windll.user32.GetCursorInfo(ctypes.byref(info))
    return bool(info.flags & 1)


async def _system_cursor_pixels(fixture: ControlledWindow, *, visible: bool) -> None:
    """检查全局箭头和文本光标的实际绘制结果。"""
    assert json.loads(await fixture.exchange("cursors")) == {"arrow": visible, "text": visible}


@pytest.mark.anyio
async def test_pointer_feedback_preserves_tip_and_returns_to_rest(controlled_window: ControlledWindow) -> None:
    frames = json.loads(await controlled_window.exchange("pointer-frames"))
    alpha: dict[str, Image.Image] = {}
    for name, encoded in frames.items():
        with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as image:
            alpha[name] = image.getchannel("A")
            # 设计热点在 (48, 48)，默认比例 0.42。形变始终围绕该点。
            assert alpha[name].getpixel((20, 20)) >= 200, name
    idle = alpha["idle"].tobytes()
    for name in ("settled", "released", "cancelled", "rest", "reduced"):
        assert alpha[name].tobytes() == idle, name
    assert alpha["moving"].tobytes() != idle
    assert sum(alpha["pressed"].tobytes()) < sum(idle)
    assert alpha["held"].tobytes() == alpha["grabbed"].tobytes() != idle
    top, bottom = (0, 0, 62, 14), (0, 27, 62, 62)
    for name in ("ripple", "dropped", "up"):
        assert sum(alpha[name].crop(top).tobytes()) > sum(alpha["idle"].crop(top).tobytes()), name
    assert sum(alpha["down"].crop(bottom).tobytes()) > sum(alpha["up"].crop(bottom).tobytes())


@pytest.mark.anyio
async def test_background_control_actions_preserve_foreground_and_pointer(
    native_executable: Path, controlled_window: ControlledWindow,
) -> None:
    session = await create_desktop_session(native_executable)
    try:
        assert session.capabilities.control_actions == ("invoke", "set_value")
        target = (await find_fixture(session, controlled_window)).reference
        await controlled_window.command("cover")
        witness = next(item for item in (await session.list_windows()).windows
                       if item.pid == controlled_window.process.pid and item.reference != target)
        if not witness.foreground:
            await session.activate(witness.reference)
        listing = await session.list_windows()
        assert [item.reference for item in listing.windows if item.foreground] == [witness.reference]
        front = await session.observe(witness.reference, screenshot=False)
        assert any(node.focused and node.automation_id == "witnessInput" for node in front.controls)
        before = json.loads(await controlled_window.exchange("state"))
        assert before["witnessFocused"]
        shot = await session.observe(target, screenshot=False)
        button = next(node for node in shot.controls if node.automation_id == "increment")
        assert button.actions == ("invoke",) and not button.focused
        command = DesktopInput(target, shot.reference, DesktopInvoke(button.index))
        clicked = await session.input(command)
        assert clicked.events_submitted == 1 and clicked.requires_observation and clicked.effect == "unverifiable"
        after = json.loads(await controlled_window.exchange("state"))
        assert after["witnessFocused"] and not after["foreground"] and not after["held"], after
        assert after["cursor"] == before["cursor"]
        with pytest.raises(DesktopError) as stale:
            await session.input(command)
        assert stale.value.code == "stale_observation"
        for text, effect in (("替换 🐱", "confirmed"), ("", "confirmed"), ("normalize", "mismatch")):
            if effect == "mismatch":
                await controlled_window.command("normalize")
            shot = await session.observe(target, screenshot=False)
            edit = next(node for node in shot.controls if node.automation_id == "textInput")
            assert edit.actions == ("set_value",) and not edit.focused
            result = await session.input(DesktopInput(target, shot.reference, DesktopSetValue(edit.index, text)))
            assert result.events_submitted == 1 and result.requires_observation and result.effect == effect
            state = json.loads(await controlled_window.exchange("state"))
            assert state["text"] == text.upper() and state["count"] == 1
            assert state["witnessFocused"] and not state["foreground"] and not state["held"], state
            assert state["cursor"] == before["cursor"]
        assert "替换" not in session.stderr_tail
    finally:
        await session.close()


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["edit", "readonly", "password", "disable", "replace"])
async def test_control_action_revalidates_live_target_before_submission(
    native_executable: Path, controlled_window: ControlledWindow, change: str,
) -> None:
    session = await create_desktop_session(native_executable)
    try:
        target = (await find_fixture(session, controlled_window)).reference
        shot = await session.observe(target, screenshot=False)
        is_button = change in ("disable", "replace")
        name = "increment" if is_button else "textInput"
        control = next(node for node in shot.controls if node.automation_id == name)
        assert control.actions == (("invoke",) if is_button else ("set_value",))
        operation = DesktopInvoke(control.index) if is_button else DesktopSetValue(control.index, "rejected text")
        await controlled_window.command(change)
        command = DesktopInput(target, shot.reference, operation)
        with pytest.raises(DesktopError) as rejected:
            await session.input(command)
        assert rejected.value.code in {"window_changed", "control_unavailable", "control_disabled", "control_changed"}
        with pytest.raises(DesktopError) as consumed:
            await session.input(command)
        assert consumed.value.code == "stale_observation"
        if change in ("readonly", "password", "disable"):
            shot = await session.observe(target, screenshot=False)
            current = next(node for node in shot.controls if node.automation_id == name)
            assert not current.actions
            if change == "password":
                assert current.password
            with pytest.raises(DesktopError) as unavailable:
                await session.input(DesktopInput(target, shot.reference, operation))
            assert unavailable.value.code == "input_rejected"
        state = json.loads(await controlled_window.exchange("state"))
        assert state["count"] == 0 and state["text"] == ("External edit" if change == "edit" else "Unicode: 中文")
        assert "rejected text" not in session.stderr_tail
    finally:
        await session.close()


@pytest.mark.anyio
async def test_keyboard_follows_observed_focus_and_allows_tab_to_change_it(
    native_executable: Path, controlled_window: ControlledWindow,
) -> None:
    session = await create_desktop_session(native_executable)
    try:
        target = (await find_fixture(session, controlled_window)).reference
        await controlled_window.command("activate")
        await session.activate(target)
        for operation in (DesktopText("wrong field"), DesktopKey(("ENTER",))):
            await controlled_window.command("focus-text")
            shot = await session.observe(target, screenshot=False)
            assert [node.automation_id for node in shot.controls if node.focused] == ["textInput"]
            await controlled_window.command("focus-button")
            with pytest.raises(DesktopError) as failure:
                await session.input(DesktopInput(target, shot.reference, operation))
            assert failure.value.code == "focus_changed"
        state = json.loads(await controlled_window.exchange("state"))
        assert not state["held"] and state["count"] == 0 and state["text"] == "Unicode: 中文"
        shot = await session.observe(target, screenshot=False)
        result = await session.input(DesktopInput(target, shot.reference, DesktopKey(("TAB",))))
        assert result.events_submitted == 2
        shot = await session.observe(target, screenshot=False)
        assert any(node.focused and node.automation_id == "textInput" for node in shot.controls)
        active = asyncio.create_task(session.input(DesktopInput(target, shot.reference, DesktopText("x" * 1024))))
        for _ in range(150):
            if "x" in json.loads(await controlled_window.exchange("state"))["text"]:
                break
            await asyncio.sleep(0.01)
        await controlled_window.command("focus-button")
        with pytest.raises(DesktopError) as interrupted:
            await active
        assert interrupted.value.code == "input_interrupted"
        state = json.loads(await controlled_window.exchange("state"))
        assert 0 < state["text"].count("x") < 1024 and not state["held"]
    finally:
        await session.close()


@pytest.mark.anyio
async def test_real_click_unicode_keys_and_stale_observation(native_executable: Path, controlled_window: ControlledWindow) -> None:
    session = await create_desktop_session(native_executable)
    try:
        window = await find_fixture(session, controlled_window)
        await controlled_window.command("activate")
        await session.activate(window.reference)
        observation = await session.observe(window.reference, screenshot=False)
        button = next(control for control in observation.controls if control.automation_id == "increment")
        command = DesktopInput(window.reference, observation.reference, DesktopClick(button.index, "left", 1))
        result = await session.input(command)
        assert result.events_submitted > 2 and result.requires_observation
        state = json.loads(await controlled_window.exchange("state"))
        assert state["count"] == 1 and state["foreground"] and not state["held"]
        with pytest.raises(DesktopError, match="expired|replaced"):
            await session.input(command)
        observation = await session.observe(window.reference, screenshot=False)
        edit = next(control for control in observation.controls if control.automation_id == "textInput")
        await session.input(DesktopInput(window.reference, observation.reference, DesktopClick(edit.index, "left", 1)))
        observation = await session.observe(window.reference, screenshot=False)
        await session.input(DesktopInput(window.reference, observation.reference, DesktopKey(("CTRL", "A"))))
        observation = await session.observe(window.reference, screenshot=False)
        text = "x" * 63 + "🐱" + "CUA 中文 🐱" * 10
        cursor_before_text = _cursor_shown_by_thread()
        active = asyncio.create_task(session.input(
            DesktopInput(window.reference, observation.reference, DesktopText(text))))
        hidden = False
        for _ in range(100):
            if not _cursor_shown_by_thread():
                hidden = True
                break
            if active.done():
                break
            await asyncio.sleep(0.01)
        assert hidden
        await active
        await asyncio.sleep(0.1)
        state = json.loads(await controlled_window.exchange("state"))
        assert state["text"] == text and not state["held"]
        assert _cursor_shown_by_thread() == cursor_before_text
        await _system_cursor_pixels(controlled_window, visible=False)
    finally:
        await session.close()
    assert session._process.returncode == 0, session.stderr_tail
    await _system_cursor_pixels(controlled_window, visible=True)


@pytest.mark.anyio
async def test_cross_process_exclusion_and_crash_release(native_executable: Path, controlled_window: ControlledWindow) -> None:
    session = await create_desktop_session(native_executable)
    other = await create_desktop_session(native_executable)
    try:
        window = await find_fixture(session, controlled_window)
        other_window = await find_fixture(other, controlled_window)
        await controlled_window.command("activate")
        await session.activate(window.reference)
        observation = await session.observe(window.reference, screenshot=True)
        other_observation = await other.observe(other_window.reference, screenshot=True)
        drag = DesktopDrag(DesktopPoint(280, 300), DesktopPoint(400, 300), 1200)
        active = asyncio.create_task(session.input(DesktopInput(window.reference, observation.reference, drag)))
        for _ in range(100):
            if json.loads(await controlled_window.exchange("state"))["held"]:
                break
            await asyncio.sleep(0.01)
        else:
            await active
            pytest.fail("Drag never held its mouse button")
        with pytest.raises(DesktopError) as failure:
            await other.input(DesktopInput(other_window.reference, other_observation.reference,
                                           DesktopMove(DesktopPoint(300, 300), 0)))
        assert failure.value.code == "desktop_busy"
        fresh = await other.observe(other_window.reference, screenshot=False)
        button = next(control for control in fresh.controls if control.automation_id == "increment")
        with pytest.raises(DesktopError) as blocked:
            await other.input(DesktopInput(other_window.reference, fresh.reference, DesktopInvoke(button.index)))
        assert blocked.value.code == "desktop_busy"
        assert json.loads(await controlled_window.exchange("state"))["count"] == 0
        session._process.kill()
        with pytest.raises(DesktopError) as failure:
            await active
        assert failure.value.code == "transport_closed"
        for _ in range(100):
            if not json.loads(await controlled_window.exchange("state"))["held"]:
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("Mouse button remained held after native process death")
        for _ in range(100):
            if _cursor_shown_by_thread():
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("Target thread's cursor display count did not recover after native process death")
        # 第一轮异常退出后，另一轮仍持有透明方案。
        await asyncio.sleep(0.2)
        await _system_cursor_pixels(controlled_window, visible=False)
    finally:
        await asyncio.gather(session.close(), other.close())
    assert session._process.returncode != 0
    assert other._process.returncode == 0, other.stderr_tail
    await _system_cursor_pixels(controlled_window, visible=True)


@pytest.mark.anyio
async def test_idle_process_death_restores_cursor(
    native_executable: Path, controlled_window: ControlledWindow,
) -> None:
    session = await create_desktop_session(native_executable)
    try:
        await find_fixture(session, controlled_window)
        await _system_cursor_pixels(controlled_window, visible=False)
        session._process.kill()
        await session._process.wait()
        for _ in range(100):
            if json.loads(await controlled_window.exchange("cursors")) == {"arrow": True, "text": True}:
                break
            await asyncio.sleep(0.02)
        else:
            pytest.fail("System cursor scheme remained transparent after an idle process died")
        assert not json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))["allocated"]
    finally:
        await session.close()


@pytest.mark.anyio
async def test_continuous_activity_external_movement_and_idle_escape(
    native_executable: Path, controlled_window: ControlledWindow,
) -> None:
    session = await create_desktop_session(native_executable)
    try:
        query = f"overlays {session._process.pid}"
        assert not json.loads(await controlled_window.exchange(query))["allocated"]
        await _system_cursor_pixels(controlled_window, visible=True)
        window = await find_fixture(session, controlled_window)
        first = json.loads(await controlled_window.exchange(query))
        await _system_cursor_pixels(controlled_window, visible=False)
        pointer = min(first["overlays"], key=lambda item: item["width"])
        glows = [item for item in first["overlays"] if item != pointer]
        assert len(glows) == first["displays"] >= 1
        assert pointer["affinity"] == 0x11 and pointer["transparent"]
        assert all(item["width"] > window.bounds.width and item["height"] > window.bounds.height
                   and item["affinity"] == 0x11 and item["transparent"] for item in glows)
        # 向本次验收进程的柔光窗口投递重复的显示器变化通知，不修改实际桌面布局。
        for glow in glows:
            for _ in range(3):
                assert ctypes.windll.user32.PostMessageW(ctypes.c_void_p(glow["handle"]), 0x007E, 32, 0)
        await asyncio.sleep(0.15)
        refreshed = json.loads(await controlled_window.exchange(query))
        assert set(refreshed["allocated"]) == set(first["allocated"])
        assert all(glow in refreshed["overlays"] for glow in glows)
        await controlled_window.command("activate")
        await session.activate(window.reference)
        observation = await session.observe(window.reference, screenshot=True)
        await session.validate_observation(window.reference, observation.reference)
        await asyncio.sleep(0.25)
        # 远程桌面可能很快把指针同步回客户端位置，按同一个采样时刻核对真实落点和跟随热点。
        origin = json.loads(await controlled_window.exchange(query))["cursor"]
        for _ in range(8):
            await controlled_window.command("pointer")
            await asyncio.sleep(0.01)
            idle = json.loads(await controlled_window.exchange(query))
            assert all(glow in idle["overlays"] for glow in glows)
            following, = [item for item in idle["overlays"] if item["handle"] == pointer["handle"]]
            if idle["cursor"] != origin and all(
                abs(following[axis] + following["width"] / 3 - idle["cursor"][axis]) <= 2 for axis in ("x", "y")
            ):
                break
        else:
            pytest.fail("The idle pointer did not follow an external move")
        await _system_cursor_pixels(controlled_window, visible=False)
        active = asyncio.create_task(session.input(DesktopInput(
            window.reference, observation.reference, DesktopMove(DesktopPoint(310, 290), 1200))))
        try:
            for _ in range(120):
                frame = json.loads(await controlled_window.exchange(query))
                assert {item["handle"] for item in frame["overlays"]} == set(first["allocated"])
                if not _cursor_shown_by_thread():
                    break
                await asyncio.sleep(0.02)
            else:
                pytest.fail("Move did not take over the target thread's cursor")
            await controlled_window.command("pointer")
            await controlled_window.command("shift")
            assert (await active).events_submitted > 1
        finally:
            if not active.done():
                active.cancel()
                await asyncio.gather(active, return_exceptions=True)
        observation = await session.observe(window.reference, screenshot=False)
        await session.input(DesktopInput(window.reference, observation.reference, DesktopKey(("ESC",))))
        observation = await session.observe(window.reference, screenshot=False)
        visible = json.loads(await controlled_window.exchange(query))["overlays"]
        assert {item["handle"] for item in visible} == set(first["allocated"])
        assert all(glow in visible for glow in glows)
        await _system_cursor_pixels(controlled_window, visible=False)
        await controlled_window.command("interrupt")
        for _ in range(50):
            if not json.loads(await controlled_window.exchange(query))["overlays"]:
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("Esc did not dismiss the indicator between calls")
        await _system_cursor_pixels(controlled_window, visible=True)
        with pytest.raises(DesktopError) as failure:
            await session.list_windows()
        assert failure.value.code == "input_stopped"
        assert await session.end_activity() is True
        assert await session.end_activity() is False
        assert not json.loads(await controlled_window.exchange(query))["allocated"]
        with pytest.raises(DesktopError) as failure:
            await session.validate_observation(window.reference, observation.reference)
        assert failure.value.code == "stale_observation"
        assert (await session.observe(window.reference, screenshot=False)).window == window.reference
        assert len(json.loads(await controlled_window.exchange(query))["overlays"]) == len(glows) + 1
        await _system_cursor_pixels(controlled_window, visible=False)
        assert await session.end_activity() is False
        assert not json.loads(await controlled_window.exchange(query))["allocated"]
        await _system_cursor_pixels(controlled_window, visible=True)
    finally:
        await session.close()


@pytest.mark.anyio
async def test_overlay_capture_exclusion_and_external_stop(native_executable: Path, controlled_window: ControlledWindow) -> None:
    session = await create_desktop_session(native_executable)
    try:
        window = await find_fixture(session, controlled_window)
        cursor_before = _cursor_shown_by_thread()
        await controlled_window.command("activate")
        await session.activate(window.reference)
        observation = await session.observe(window.reference, screenshot=True)
        active = asyncio.create_task(session.input(DesktopInput(window.reference, observation.reference,
            DesktopDrag(DesktopPoint(280, 300), DesktopPoint(400, 300), 1200))))
        for _ in range(100):
            if json.loads(await controlled_window.exchange("state"))["held"]:
                break
            await asyncio.sleep(0.01)
        else:
            await active
            pytest.fail("Drag never held its mouse button")
        assert not _cursor_shown_by_thread()
        visuals = json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))
        assert len(visuals["overlays"]) == visuals["displays"] + 1
        assert all(item["affinity"] == 0x11 and item["transparent"] for item in visuals["overlays"])
        assert visuals["pixel"] == [22, 38, 65]
        await controlled_window.command("interrupt")
        with pytest.raises(DesktopError) as failure:
            await active
        assert failure.value.code == "user_interrupted" and "Never replay" in failure.value.detail
        assert not json.loads(await controlled_window.exchange("state"))["held"]
        assert not json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))["overlays"]
        assert _cursor_shown_by_thread() == cursor_before
        await _system_cursor_pixels(controlled_window, visible=True)
        with pytest.raises(DesktopError) as failure:
            await session.input(DesktopInput(window.reference, observation.reference, DesktopKey(("TAB",))))
        assert failure.value.code == "input_stopped"
        assert await session.end_activity() is True
    finally:
        await session.close()


@pytest.mark.anyio
async def test_window_change_stops_input_but_keeps_screen_glow(
    native_executable: Path, controlled_window: ControlledWindow,
) -> None:
    """窗口移动时拒绝旧观察，屏幕柔光与目标窗口的位置无关。"""
    session = await create_desktop_session(native_executable)
    try:
        window = await find_fixture(session, controlled_window)
        await controlled_window.command("activate")
        await session.activate(window.reference)
        observation = await session.observe(window.reference, screenshot=True)
        active = asyncio.create_task(session.input(DesktopInput(window.reference, observation.reference,
            DesktopDrag(DesktopPoint(280, 300), DesktopPoint(400, 300), 1200))))
        for _ in range(100):
            if json.loads(await controlled_window.exchange("state"))["held"]:
                break
            await asyncio.sleep(0.01)
        else:
            await active
            pytest.fail("Drag never held its mouse button")
        before = json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))
        assert len(before["overlays"]) == before["displays"] + 1
        await controlled_window.command("move")
        with pytest.raises(DesktopError) as failure:
            await active
        assert failure.value.code == "input_interrupted" and "window_changed" in failure.value.detail
        assert not json.loads(await controlled_window.exchange("state"))["held"]
        remaining = json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))["overlays"]
        assert {item["handle"] for item in remaining} == set(before["allocated"])
        await _system_cursor_pixels(controlled_window, visible=False)
    finally:
        await session.close()


@pytest.mark.anyio
async def test_real_coordinate_click_drag_scroll_and_cancel(native_executable: Path, controlled_window: ControlledWindow) -> None:
    session = await create_desktop_session(native_executable)
    try:
        window = await find_fixture(session, controlled_window)
        await controlled_window.command("activate")
        await session.activate(window.reference)
        observation = await session.observe(window.reference, screenshot=True)
        button = next(control for control in observation.controls if control.automation_id == "increment")
        assert button.bounds is not None and observation.image is not None
        scale_x = observation.image.width / observation.bounds.width
        scale_y = observation.image.height / observation.bounds.height
        point = DesktopPoint(round((button.bounds.x + button.bounds.width / 2) * scale_x),
                             round((button.bounds.y + button.bounds.height / 2) * scale_y))
        await session.input(DesktopInput(window.reference, observation.reference, DesktopClick(point, "left", 1)))
        assert json.loads(await controlled_window.exchange("state"))["count"] == 1
        observation = await session.observe(window.reference, screenshot=True)
        await session.input(DesktopInput(window.reference, observation.reference,
                                        DesktopScroll(DesktopPoint(500, 290), 0, -2)))
        assert json.loads(await controlled_window.exchange("state"))["wheel"] == -240
        observation = await session.observe(window.reference, screenshot=True)
        edit = next(control for control in observation.controls if control.automation_id == "textInput")
        assert edit.bounds is not None
        start = DesktopPoint(round((edit.bounds.x + 5) * scale_x), round((edit.bounds.y + 10) * scale_y))
        end = DesktopPoint(start.x + 90, start.y)
        await session.input(DesktopInput(window.reference, observation.reference, DesktopDrag(start, end, 400)))
        state = json.loads(await controlled_window.exchange("state"))
        assert state["selection"] > 0 and not state["held"]
        observation = await session.observe(window.reference, screenshot=True)
        active = asyncio.create_task(session.input(DesktopInput(window.reference, observation.reference, DesktopDrag(start, end, 1200))))
        for _ in range(100):
            if json.loads(await controlled_window.exchange("state"))["held"]:
                break
            await asyncio.sleep(0.01)
        else:
            await active
            pytest.fail("Drag never held its mouse button")
        active.cancel()
        with pytest.raises(asyncio.CancelledError):
            await active
        assert not json.loads(await controlled_window.exchange("state"))["held"]
        assert session._process.returncode == 0, session.stderr_tail
    finally:
        await session.close()


@pytest.mark.anyio
async def test_pointer_persists_and_tracks_input_between_calls(
    native_executable: Path, controlled_window: ControlledWindow,
) -> None:
    session = await create_desktop_session(native_executable)
    try:
        window = await find_fixture(session, controlled_window)
        await controlled_window.command("activate")
        await session.activate(window.reference)
        idle = json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))
        handles = set(idle["allocated"])
        pointer = min(idle["overlays"], key=lambda item: item["width"])
        glows = [item for item in idle["overlays"] if item != pointer]
        assert len(handles) == idle["displays"] + 1 and len(glows) == idle["displays"]
        pointer_sizes = []
        for size in ("restore", "large", "restore"):
            await controlled_window.command(size)
            window = await find_fixture(session, controlled_window)
            observation = await session.observe(window.reference, screenshot=True)
            cursor = json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))["cursor"]
            x = 280 if abs(cursor["x"] - window.bounds.x - 400) < 60 else 400
            active = asyncio.create_task(session.input(DesktopInput(window.reference, observation.reference,
                DesktopMove(DesktopPoint(x, 300), 1200))))
            positions = []
            distances = []
            widths = []
            try:
                while not active.done():
                    state = json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))
                    assert set(state["allocated"]) == handles
                    assert all(glow in state["overlays"] for glow in glows)
                    assert {item["handle"] for item in state["overlays"]} == handles
                    pointer = min(state["overlays"], key=lambda item: item["width"])
                    assert pointer["affinity"] == 0x11 and pointer["transparent"]
                    widths.append(pointer["width"] / window.display_scale)
                    positions.append((pointer["x"], pointer["y"]))
                    # 热点距小窗口左上角约三分之一宽度，允许一个渲染帧内的位置差。
                    hotspot = pointer["width"] / 3
                    distances.append(max(abs(pointer["x"] + hotspot - state["cursor"]["x"]),
                                         abs(pointer["y"] + hotspot - state["cursor"]["y"])))
                    await asyncio.sleep(0.04)
                await active
            finally:
                if not active.done():
                    active.cancel()
                    await asyncio.gather(active, return_exceptions=True)
            assert len(set(positions)) >= 3
            assert sorted(distances)[len(distances) // 2] < 12
            assert widths and all(53 <= width <= 67 for width in widths)
            pointer_sizes.append(sorted(widths)[len(widths) // 2])
            idle = json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))
            assert {item["handle"] for item in idle["overlays"]} == handles
            assert all(glow in idle["overlays"] for glow in glows)
            await _system_cursor_pixels(controlled_window, visible=False)
        assert pointer_sizes[0] < pointer_sizes[1]
        assert pointer_sizes[0] == pointer_sizes[2]
    finally:
        await session.close()
    closed = json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))
    assert not closed["allocated"] and not closed["overlays"]
