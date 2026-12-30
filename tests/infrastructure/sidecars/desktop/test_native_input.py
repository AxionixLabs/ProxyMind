import asyncio
import ctypes
import json
from pathlib import Path

import pytest

from agent.ports.desktop import (
    DesktopClick,
    DesktopControl,
    DesktopDrag,
    DesktopError,
    DesktopInput,
    DesktopInvoke,
    DesktopKey,
    DesktopMove,
    DesktopObservation,
    DesktopPoint,
    DesktopScroll,
    DesktopSetValue,
    DesktopText,
)
from infrastructure.sidecars.desktop.session import DesktopSidecarSession
from infrastructure.sidecars.desktop.session import create_desktop_session
from tests.infrastructure.sidecars.desktop.test_native_reliability import (
    ControlledWindow,
    controlled_window,
    find_fixture,
)


async def _system_pointer_fixture(executable: Path) -> DesktopSidecarSession:
    """仅在验证系统输入、物理拖动和中断释放时显式启动独立的测试会话。"""
    return await DesktopSidecarSession.start(
        (str(executable.resolve()), "--allow-system-pointer"), expected_platform="windows",
    )


class _CursorPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _CursorInfo(ctypes.Structure):
    _fields_ = [
        ("size", ctypes.c_uint), ("flags", ctypes.c_uint),
        ("cursor", ctypes.c_void_p), ("position", _CursorPoint),
    ]


def _cursor_shown_by_thread() -> bool:
    """确认系统输入队列的光标显示计数未被驱动改变。"""
    info = _CursorInfo()
    info.size = ctypes.sizeof(info)
    assert ctypes.windll.user32.GetCursorInfo(ctypes.byref(info))
    return bool(info.flags & 1)


async def _system_cursor_pixels(fixture: ControlledWindow) -> None:
    """检查全局箭头和文本光标的实际绘制结果。"""
    assert json.loads(await fixture.exchange("cursors")) == {"arrow": True, "text": True}


async def _control_feedback(fixture: ControlledWindow, pid: int, shot: DesktopObservation, control: DesktopControl) -> int:
    """独立绘制线程在下一帧将反馈移至 UIA 控件中心，系统鼠标保持原位。"""
    assert control.bounds is not None
    x = shot.bounds.x + control.bounds.x + control.bounds.width / 2
    y = shot.bounds.y + control.bounds.y + control.bounds.height / 2
    for _ in range(40):
        sample = json.loads(await fixture.exchange(f"overlays {pid}"))
        assert len(sample["overlays"]) == sample["displays"] + 1
        pointer = min(sample["overlays"], key=lambda item: item["width"])
        if abs(pointer["x"] + pointer["width"] / 2 - x) < 2 and abs(pointer["y"] + pointer["height"] / 2 - y) < 2:
            assert pointer["transparent"] and pointer["affinity"] == 0x11
            return pointer["handle"]
        await asyncio.sleep(0.025)
    pytest.fail("The feedback window did not reach the verified control center")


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
        feedback = await _control_feedback(controlled_window, session._process.pid, shot, button)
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
            assert await _control_feedback(controlled_window, session._process.pid, shot, edit) == feedback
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
    session = await _system_pointer_fixture(native_executable)
    try:
        window = await find_fixture(session, controlled_window)
        await controlled_window.command("activate")
        await session.activate(window.reference)
        observation = await session.observe(window.reference, screenshot=False)
        button = next(control for control in observation.controls if control.automation_id == "increment")
        command = DesktopInput(window.reference, observation.reference, DesktopClick(button.index, "left", 1))
        result = await session.input(command)
        assert result.events_submitted == 1 and result.requires_observation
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
        hide_while_typing = ctypes.c_int()
        assert ctypes.windll.user32.SystemParametersInfoW(0x1020, 0, ctypes.byref(hide_while_typing), 0)  # SPI_GETMOUSEVANISH
        cursor_before_text = _cursor_shown_by_thread()
        await _system_cursor_pixels(controlled_window)
        active = asyncio.create_task(session.input(
            DesktopInput(window.reference, observation.reference, DesktopText(text))))
        while not active.done():
            if not hide_while_typing.value:
                assert _cursor_shown_by_thread() == cursor_before_text
            await _system_cursor_pixels(controlled_window)
            await asyncio.sleep(0.02)
        result = await active
        # SendInput 只确认入队。每个 UTF-16 单元提交一对事件，只轮询回读，不重发文本。
        assert result.events_submitted == len(text.encode("utf-16-le"))
        async with asyncio.timeout(2):
            while True:
                state = json.loads(await controlled_window.exchange("state"))
                if state["text"] == text:
                    break
                await asyncio.sleep(0.025)
        await asyncio.sleep(0.05)
        state = json.loads(await controlled_window.exchange("state"))
        assert state["text"] == text and not state["held"]
        # Windows 可在键入时自动隐藏指针。移动后必须恢复，且两种系统光标都能正常绘制。
        await controlled_window.command("pointer")
        for _ in range(50):
            if _cursor_shown_by_thread():
                break
            await asyncio.sleep(0.01)
        assert _cursor_shown_by_thread()
        await _system_cursor_pixels(controlled_window)
    finally:
        await session.close()
    assert session._process.returncode == 0, session.stderr_tail
    await _system_cursor_pixels(controlled_window)


@pytest.mark.anyio
async def test_window_pointer_refuses_custom_surface_without_system_input(
    native_executable: Path, controlled_window: ControlledWindow,
) -> None:
    session = await create_desktop_session(native_executable)
    try:
        window = await find_fixture(session, controlled_window)
        await controlled_window.command("activate")
        await session.activate(window.reference)
        before = json.loads(await controlled_window.exchange("state"))
        sample = await session.observe(window.reference, screenshot=True)
        with pytest.raises(DesktopError) as rejected:
            await session.input(DesktopInput(window.reference, sample.reference, DesktopMove(DesktopPoint(300, 300), 0)))
        assert rejected.value.code == "input_rejected"
        assert json.loads(await controlled_window.exchange("state")) == before
    finally:
        await session.close()


@pytest.mark.anyio
async def test_cross_process_exclusion_and_crash_release(native_executable: Path, controlled_window: ControlledWindow) -> None:
    session = await _system_pointer_fixture(native_executable)
    other = await create_desktop_session(native_executable)
    try:
        other_window = await find_fixture(other, controlled_window)
        other_observation = await other.observe(other_window.reference, screenshot=True)
        button = next(control for control in other_observation.controls if control.automation_id == "increment")
        assert not await other.end_activity()
        window = await find_fixture(session, controlled_window)
        with pytest.raises(DesktopError) as busy:
            await other.list_windows()
        assert busy.value.code == "desktop_busy"
        await controlled_window.command("activate")
        await session.activate(window.reference)
        observation = await session.observe(window.reference, screenshot=True)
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
        with pytest.raises(DesktopError) as read:
            await other.observe(other_window.reference, screenshot=False)
        assert read.value.code == "desktop_busy"
        with pytest.raises(DesktopError) as blocked:
            await other.input(DesktopInput(other_window.reference, other_observation.reference, DesktopInvoke(button.index)))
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
        # 一个活动异常退出不能改变其他活动或用户的指针方案。
        await asyncio.sleep(0.2)
        await _system_cursor_pixels(controlled_window)
        await find_fixture(other, controlled_window)
        with pytest.raises(DesktopError) as stale:
            await other.validate_observation(other_window.reference, other_observation.reference)
        assert stale.value.code == "stale_observation"
    finally:
        await asyncio.gather(session.close(), other.close())
    assert session._process.returncode != 0
    assert other._process.returncode == 0, other.stderr_tail
    await _system_cursor_pixels(controlled_window)


@pytest.mark.anyio
async def test_idle_process_death_preserves_cursor(
    native_executable: Path, controlled_window: ControlledWindow,
) -> None:
    session = await create_desktop_session(native_executable)
    try:
        await find_fixture(session, controlled_window)
        await _system_cursor_pixels(controlled_window)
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
    session = await _system_pointer_fixture(native_executable)
    try:
        query = f"overlays {session._process.pid}"
        assert not json.loads(await controlled_window.exchange(query))["allocated"]
        await _system_cursor_pixels(controlled_window)
        window = await find_fixture(session, controlled_window)
        first = json.loads(await controlled_window.exchange(query))
        await _system_cursor_pixels(controlled_window)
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
                abs(following[axis] + following["width"] / 2 - idle["cursor"][axis]) <= 2 for axis in ("x", "y")
            ):
                break
        else:
            pytest.fail("The idle pointer did not follow an external move")
        await _system_cursor_pixels(controlled_window)
        active = asyncio.create_task(session.input(DesktopInput(
            window.reference, observation.reference, DesktopMove(DesktopPoint(310, 290), 1200))))
        try:
            for _ in range(120):
                frame = json.loads(await controlled_window.exchange(query))
                assert {item["handle"] for item in frame["overlays"]} == set(first["allocated"])
                assert _cursor_shown_by_thread()
                if frame["cursor"] != idle["cursor"]:
                    break
                await asyncio.sleep(0.02)
            else:
                pytest.fail("Move did not advance the pointer")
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
        await _system_cursor_pixels(controlled_window)
        await controlled_window.command("interrupt")
        for _ in range(50):
            if not json.loads(await controlled_window.exchange(query))["overlays"]:
                break
            await asyncio.sleep(0.01)
        else:
            pytest.fail("Esc did not dismiss the indicator between calls")
        await _system_cursor_pixels(controlled_window)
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
        await _system_cursor_pixels(controlled_window)
        assert await session.end_activity() is False
        assert not json.loads(await controlled_window.exchange(query))["allocated"]
        await _system_cursor_pixels(controlled_window)
    finally:
        await session.close()


@pytest.mark.anyio
async def test_overlay_capture_exclusion_and_external_stop(native_executable: Path, controlled_window: ControlledWindow) -> None:
    session = await _system_pointer_fixture(native_executable)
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
        assert _cursor_shown_by_thread() == cursor_before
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
        await _system_cursor_pixels(controlled_window)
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
    session = await _system_pointer_fixture(native_executable)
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
        await _system_cursor_pixels(controlled_window)
    finally:
        await session.close()


@pytest.mark.anyio
async def test_real_coordinate_click_drag_scroll_and_cancel(native_executable: Path, controlled_window: ControlledWindow) -> None:
    session = await _system_pointer_fixture(native_executable)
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
async def test_pointer_persists_at_action_target_between_calls(
    native_executable: Path, controlled_window: ControlledWindow,
) -> None:
    session = await _system_pointer_fixture(native_executable)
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
            assert observation.image is not None
            target_x = observation.bounds.x + x * observation.bounds.width / observation.image.width
            target_y = observation.bounds.y + 300 * observation.bounds.height / observation.image.height
            span = max(abs(cursor["x"] - target_x), abs(cursor["y"] - target_y))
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
                    # 系统输入时中空环随真实鼠标移动，不能预先飞到目标。
                    assert abs(pointer["width"] - pointer["height"]) <= 1
                    hotspot = pointer["width"] / 2
                    distances.append(max(abs(pointer["x"] + hotspot - state["cursor"]["x"]),
                                         abs(pointer["y"] + hotspot - state["cursor"]["y"])))
                    await asyncio.sleep(0.015)
                await active
            finally:
                if not active.done():
                    active.cancel()
                    await asyncio.gather(active, return_exceptions=True)
            assert len(set(positions)) >= 3
            assert sorted(distances)[int(0.95 * len(distances))] <= 2 + span * 0.08
            assert max(distances) <= 2 + span * 0.15
            assert widths and all(abs(width - 96) <= 1 for width in widths)
            pointer_sizes.append(sorted(widths)[len(widths) // 2])
            idle = json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))
            assert {item["handle"] for item in idle["overlays"]} == handles
            resting = min(idle["overlays"], key=lambda item: item["width"])
            assert abs(resting["x"] + resting["width"] / 2 - target_x) <= 2
            assert abs(resting["y"] + resting["height"] / 2 - target_y) <= 2
            assert all(glow in idle["overlays"] for glow in glows)
            await _system_cursor_pixels(controlled_window)
        assert pointer_sizes[0] == pointer_sizes[1] == pointer_sizes[2]
    finally:
        await session.close()
    closed = json.loads(await controlled_window.exchange(f"overlays {session._process.pid}"))
    assert not closed["allocated"] and not closed["overlays"]
