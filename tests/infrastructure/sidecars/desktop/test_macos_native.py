import asyncio
import base64
import hashlib
import io
import json
import os
import signal
import statistics
import sys
import typing
from contextlib import asynccontextmanager
from dataclasses import (
    dataclass,
    replace,
)
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    patch,
)

import pytest
from PIL import (
    Image,
    ImageChops,
    ImageGrab,
)
from pydantic import BaseModel

from agent.domain.policies import preset_permissions
from agent.harness.sessions.desktop import DesktopRuntime
from agent.ports.desktop import (
    DesktopActivity,
    DesktopClick,
    DesktopDrag,
    DesktopError,
    DesktopInput,
    DesktopInvoke,
    DesktopKey,
    DesktopMove,
    DesktopObservation,
    DesktopPoint,
    DesktopScroll,
    DesktopScope,
    DesktopSetValue,
    DesktopText,
    DesktopWindow,
    DesktopWindows,
    ListDesktopWindows,
    ObserveDesktopWindow,
    ValidateDesktopObservation,
)
from infrastructure.sidecars.assets import desktop_runtime_files
from infrastructure.sidecars.desktop.install import DesktopRuntimeInstaller
from infrastructure.sidecars.desktop.protocol import (
    decode_capabilities,
    decode_response,
    encode_request,
)
from infrastructure.sidecars.desktop.session import (
    DesktopSidecarSession,
    create_desktop_session,
)
from infrastructure.update.runtime import Upgrade
from infrastructure.update.zyra import RuntimeSource
from tests.fixtures.computer import computer_harness
from tests.infrastructure.sidecars.desktop.test_glow_preview import check_primary_light


@asynccontextmanager
async def native_process(executable: Path, *, guard: bool = False) -> typing.AsyncIterator[asyncio.subprocess.Process]:
    """测试拥有真实子进程，失败路径也关闭输入和回收管道。"""
    process = await asyncio.create_subprocess_exec(str(executable), *(["--release-input"] if guard else []),
        "--parent-pid", str(os.getpid()), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    try:
        yield process
    finally:
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.wait_for(process.communicate(), 4)
        except TimeoutError:
            process.kill()
            await process.communicate()


@pytest.mark.anyio
async def test_macos_protocol_strictness_unicode_and_eof(macos_executable: Path) -> None:
    hello = encode_request("中文🙂", "hello", {})
    invalid = b'{"v":1,"id":"invalid","action":"hello","parameters":{"x":1,"x":2}}\n'
    version = b'{"v":2,"id":"version","action":"hello","parameters":{}}\n'
    async with native_process(macos_executable) as process:
        stdout, stderr = await asyncio.wait_for(process.communicate(hello + hello + invalid + version), 10)
        lines = stdout.splitlines(keepends=True)
        assert process.returncode == 0 and len(lines) == 4, stderr.decode()
        capabilities = decode_capabilities(decode_response(lines[0], "中文🙂"))
        assert capabilities.platform == "macos" and capabilities.coordinate_space == "logical_screen_points"
        assert "end_activity" in capabilities.actions
        assert capabilities.control_actions == (("invoke", "set_value") if capabilities.input_supported else ())
        assert [json.loads(line)["error"]["code"] for line in lines[1:]] == ["duplicate_request", "invalid_request", "protocol_version"]
        diagnostics = [json.loads(line) for line in stderr.splitlines()]
        assert len(diagnostics) == 3
        assert all({"id", "action", "phase", "code"} <= item.keys() for item in diagnostics)


@pytest.mark.anyio
async def test_macos_end_activity_is_strict_and_idle_without_input_permissions(macos_executable: Path) -> None:
    async with native_process(macos_executable) as process:
        payload = encode_request("invalid", "end_activity", {"stop": True}) + encode_request("end", "end_activity", {})
        before = encode_request("before", "end_activity", {})
        stdout, stderr = await asyncio.wait_for(process.communicate(before + encode_request("hello", "hello", {}) + payload), 5)
        assert process.returncode == 0, stderr.decode()
        premature, hello, invalid, completed = stdout.splitlines(keepends=True)
        with pytest.raises(DesktopError) as uninitialized:
            decode_response(premature, "before")
        assert uninitialized.value.code == "protocol_error"
        decode_capabilities(decode_response(hello, "hello"))
        with pytest.raises(DesktopError) as rejected:
            decode_response(invalid, "invalid")
        assert rejected.value.code == "invalid_request"
        assert decode_response(completed, "end") == {"stopped": False}


@pytest.mark.anyio
@pytest.mark.parametrize("frame", [b'{"v":1', b" " * 65536 + b"\n"])
async def test_macos_incomplete_and_oversized_frame_terminates(macos_executable: Path, frame: bytes) -> None:
    async with native_process(macos_executable) as process:
        stdout, stderr = await asyncio.wait_for(process.communicate(frame), 5)
        assert process.returncode == 1 and not stdout
        assert json.loads(stderr)["code"] in {"truncated_frame", "request_limit"}


@pytest.mark.anyio
async def test_macos_fragmented_unicode_and_exact_frame_limit(macos_executable: Path) -> None:
    first = encode_request("分片", "hello", {})
    last = encode_request("boundary", "hello", {})
    payload = first + last[:-1] + b" " * (65536 - len(last)) + b"\n"
    split = payload.index("分".encode()) + 1
    async with native_process(macos_executable) as process:
        assert process.stdin is not None
        process.stdin.write(payload[:split])
        await process.stdin.drain()
        await asyncio.sleep(0.02)
        stdout, stderr = await asyncio.wait_for(process.communicate(payload[split:]), 5)
        assert process.returncode == 0 and not stderr
        assert [json.loads(line)["id"] for line in stdout.splitlines()] == ["分片", "boundary"]


@pytest.mark.anyio
async def test_macos_release_guard_lease_and_eof(macos_executable: Path) -> None:
    async def command(process: asyncio.subprocess.Process, text: str) -> bytes:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(text.encode() + b"\n")
        await process.stdin.drain()
        return await asyncio.wait_for(process.stdout.readline(), 2)

    async with native_process(macos_executable, guard=True) as first, native_process(macos_executable, guard=True) as second:
        assert await command(first, "begin 1") == b"ok\n"
        assert await command(second, "begin 2") == b"busy\n"
        assert first.stdin is not None
        first.stdin.close()
        assert await asyncio.wait_for(first.wait(), 2) == 0
        assert await command(second, "begin 2") == b"ok\n"
        assert await command(second, "end") == b"ok\n"


@pytest.mark.anyio
async def test_macos_diagnostics_are_bounded(macos_executable: Path) -> None:
    async with native_process(macos_executable) as process:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(encode_request("hello", "hello", {}))
        await process.stdin.drain()
        decode_capabilities(decode_response(await asyncio.wait_for(process.stdout.readline(), 5), "hello"))
        for index in range(300):
            process.stdin.write(encode_request(str(index), "unknown", {}))
            await process.stdin.drain()
            response = await asyncio.wait_for(process.stdout.readline(), 5)
            assert json.loads(response)["error"]["code"] == "unsupported_action"
        process.stdin.close()
        _, stderr = await asyncio.wait_for(process.communicate(), 5)
        assert len(stderr.splitlines()) == 256


@pytest.mark.anyio
async def test_macos_backpressure_terminates_without_a_stdout_reader(macos_executable: Path) -> None:
    read_fd, write_fd = os.pipe()
    try:
        process = await asyncio.create_subprocess_exec(str(macos_executable), "--parent-pid", str(os.getpid()),
            stdin=asyncio.subprocess.PIPE, stdout=write_fd, stderr=asyncio.subprocess.DEVNULL)
        os.close(write_fd)
        write_fd = -1
        try:
            assert process.stdin is not None
            try:
                for index in range(1500):
                    process.stdin.write(encode_request(f"{index:0128}", "hello", {}))
                    await process.stdin.drain()
                    await asyncio.sleep(0.001)
            except (BrokenPipeError, ConnectionResetError):
                pass
            assert await asyncio.wait_for(process.wait(), 8) == 1
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
    finally:
        os.close(read_fd)
        if write_fd >= 0:
            os.close(write_fd)


@pytest.mark.anyio
async def test_macos_overlay_preview_exits_without_input(macos_executable: Path) -> None:
    process = await asyncio.create_subprocess_exec(str(macos_executable), "--preview", "1",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 5)
        assert process.returncode == 0 and not stdout, stderr.decode()
    finally:
        if process.returncode is None:
            process.kill()
            await process.communicate()


@pytest.mark.anyio
async def test_macos_native_parent_exit_and_signal_cleanup(macos_executable: Path) -> None:
    # 中间宿主退出后留下 stdout 管道；EOF 证明原生子进程已退出并关闭描述符。
    script = ("import subprocess,sys; p=subprocess.Popen([sys.argv[1],'--parent-pid',str(__import__('os').getpid())],"
              "stdin=subprocess.PIPE); print(p.pid,flush=True); sys.stdin.readline()")
    parent = await asyncio.create_subprocess_exec(sys.executable, "-c", script, str(macos_executable),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        assert parent.stdout is not None
        child_pid = int(await asyncio.wait_for(parent.stdout.readline(), 5))
        parent.kill()
        await asyncio.wait_for(parent.communicate(), 5)
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)
    finally:
        if parent.returncode is None:
            parent.kill()
            await parent.communicate()
    async with native_process(macos_executable) as process:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(encode_request("ready", "hello", {}))
        await process.stdin.drain()
        await asyncio.wait_for(process.stdout.readline(), 5)
        process.send_signal(signal.SIGTERM)
        await asyncio.wait_for(process.communicate(), 3)


@pytest.mark.anyio
async def test_macos_real_bundle_install_and_launch(macos_executable: Path, tmp_path: Path) -> None:
    release = macos_executable.parents[4]
    metadata = json.loads((release / "artifact.json").read_bytes())
    body = (release / metadata["filename"]).read_bytes()
    assert hashlib.sha256(body).hexdigest() == metadata["hash"]
    root = tmp_path / metadata["hash"]
    Upgrade.safe_extract_zip(release / metadata["filename"], root)
    executable = root / macos_executable.relative_to(release / "runtime")
    executable.chmod(0o755)
    receipt = json.dumps({
        "component": "cua", "target": "darwin-arm64", "version": metadata["version"],
        "manifestSha256": root.name, "root": str(root), "entry": str(executable),
    }).encode()
    with (
        patch.object(RuntimeSource, "invoke", side_effect=[None, receipt, receipt]),
        patch.object(RuntimeSource, "schedule"),
    ):
        installed = await DesktopRuntimeInstaller(tmp_path, platform="darwin").ensure()
        assert len(desktop_runtime_files(installed.parents[3], platform="darwin")) >= 3
        session = await create_desktop_session(installed, platform="darwin")
        try:
            assert session.capabilities.platform == "macos"
        finally:
            await session.close()
        assert await DesktopRuntimeInstaller(tmp_path, platform="darwin").ensure() == installed


@pytest.mark.anyio
async def test_macos_fixture_observation_input_and_stale_identity(macos_executable: Path, repository_root: Path, tmp_path: Path) -> None:
    session = await create_desktop_session(macos_executable, platform="darwin")
    fixture: asyncio.subprocess.Process | None = None
    try:
        try:
            await session.list_windows()
        except DesktopError as error:
            if error.code == "accessibility_denied":
                pytest.skip("Grant Accessibility to the responsible host application and reset before native GUI acceptance")
            raise
        if not session.capabilities.capture_supported or not session.capabilities.input_supported:
            pytest.skip("Native GUI acceptance requires Screen Recording, Accessibility and Input Monitoring")
        executable = repository_root / ".cache/cua-macos-fixture/release/desktop-fixture"
        assert executable.is_file(), "Build tests/fixtures/cua_macos first"
        fixture = await asyncio.create_subprocess_exec(str(executable), stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        assert fixture.stdout is not None and fixture.stdin is not None
        initial = json.loads(await asyncio.wait_for(fixture.stdout.readline(), 5))
        assert initial["ready"]
        window = None
        listing = await session.list_windows()
        for _ in range(30):
            listing = await session.list_windows()
            window = next((window for window in listing.windows if window.pid == fixture.pid), None)
            if window is not None:
                break
            await asyncio.sleep(0.1)
        assert window is not None, {"truncated": listing.truncated, "pids": [window.pid for window in listing.windows]}
        activation = await session.activate(window.reference)
        assert activation.requires_observation and activation.effect == "unverifiable"
        await asyncio.sleep(0.2)
        state = await session.observe(window.reference, screenshot=True)
        assert state.tree_error is None and state.image is not None
        image = Image.open(io.BytesIO(state.image.content))
        image.load()
        image.save(tmp_path / "macos-fixture.png")
        assert image.size == (state.image.width, state.image.height)
        assert image.width >= 640 and image.height >= 380
        assert max(abs(a-b) for a, b in zip(image.convert("RGB").getpixel((40, image.height-40)), (22, 38, 65))) <= 3
        counter = next(control for control in state.controls if control.automation_id == "increment")
        result = await session.input(DesktopInput(window.reference, state.reference, DesktopClick(counter.index, "left", 1)))
        assert result.events_submitted >= 2 and result.effect == "unverifiable"
        with pytest.raises(DesktopError, match="Observation"):
            await session.validate_observation(window.reference, state.reference)
        state = await session.observe(window.reference, screenshot=False)
        entry = next(control for control in state.controls if control.automation_id == "entry")
        await session.input(DesktopInput(window.reference, state.reference, DesktopClick(entry.index, "left", 1)))
        state = await session.observe(window.reference, screenshot=False)
        await session.input(DesktopInput(window.reference, state.reference, DesktopKey(("WIN", "A"))))
        state = await session.observe(window.reference, screenshot=False)
        await session.input(DesktopInput(window.reference, state.reference, DesktopText("中文🙂 CUA")))
        fixture.stdin.write(b"state\n")
        await fixture.stdin.drain()
        result = json.loads(await asyncio.wait_for(fixture.stdout.readline(), 2))
        assert result["count"] == 1 and result["text"] == "中文🙂 CUA"
        assert result["heldKeys"] == [] and result["heldButtons"] == []
        state = await session.observe(window.reference, screenshot=False)
        fixture.stdin.write(b"move\n")
        await fixture.stdin.drain()
        await fixture.stdout.readline()
        with pytest.raises(DesktopError) as changed:
            await session.validate_observation(window.reference, state.reference)
        assert changed.value.code == "window_changed"
        fixture.stdin.write(b"close\n")
        await fixture.stdin.drain()
        await fixture.stdout.readline()
        with pytest.raises(DesktopError) as closed:
            await session.observe(window.reference, screenshot=False)
        assert closed.value.code == "stale_window"
    finally:
        await session.close()
        if fixture is not None:
            if fixture.stdin is not None:
                fixture.stdin.close()
            await asyncio.wait_for(fixture.communicate(), 5)


class FixtureInputEvent(BaseModel):
    type: int
    flags: int
    sourcePID: int


class MotionSample(BaseModel):
    listening: bool
    timestamps: list[int]


class FixtureState(BaseModel):
    ready: bool
    count: int
    text: str
    otherText: str
    heldKeys: list[int]
    hardwareKeys: list[int]
    flags: int
    heldButtons: list[int]
    drags: int
    scrolls: int
    blockerClicks: int
    events: list[FixtureInputEvent]


class DisplayFrame(BaseModel):
    x: float
    y: float
    width: float
    height: float


class ScreenFrame(DisplayFrame):
    usableTop: float


class FixtureOverlay(DisplayFrame):
    id: int
    title: str
    visible: bool
    alpha: float


class OverlaySample(BaseModel):
    windows: list[FixtureOverlay]
    displays: list[ScreenFrame]
    reduceMotion: bool
    cursorX: float
    cursorY: float
    frontmostPID: int


@dataclass
class MacWindow:
    process: asyncio.subprocess.Process

    async def exchange(self, command: str) -> bytes:
        """等待专用测试窗口确认命令，不扩展生产 IPC。"""
        assert self.process.stdin is not None and self.process.stdout is not None
        self.process.stdin.write(command.encode() + b"\n")
        await self.process.stdin.drain()
        return await asyncio.wait_for(self.process.stdout.readline(), 5)

    async def state(self, command: str = "state") -> FixtureState:
        """读取夹具输入结果及系统按下状态。"""
        return FixtureState.model_validate_json(await self.exchange(command))

    async def overlays(self, pid: int) -> OverlaySample:
        """从 Window Server 读取指定进程的真实窗口和系统指针位置。"""
        return OverlaySample.model_validate_json(await self.exchange(f"overlays {pid}"))

    async def wait_for_panels(self, pid: int, *, active: bool, target: tuple[float, float] | None = None) -> OverlaySample:
        """等待 Window Server 发布各屏完整几何或完成撤场。窗口数先于最终位置到达。"""
        for _ in range(100):
            sample = await self.overlays(pid)
            if active and matching_panel_ids(sample, target) is not None:
                return sample
            if not active and sample.displays and not any(item.visible for item in sample.windows):
                return sample
            await asyncio.sleep(0.025)
        pytest.fail(f"Unexpected macOS overlay state for active={active}: {sample}")


def cursor_candidates(sample: OverlaySample) -> list[FixtureOverlay]:
    """识别 Sky 的固定尺寸指针面板，图像随操作和系统光标位置变化。"""
    return [item for item in sample.windows if item.visible and item.alpha > 0.5
            and abs(item.width - 96) <= 1 and abs(item.height - 96) <= 1]


def cursor_panel(sample: OverlaySample) -> FixtureOverlay:
    """物理输入和虚拟控件操作共用一个反馈窗口。"""
    cursors = cursor_candidates(sample)
    assert len(cursors) == 1, sample
    return cursors[0]


def pointer_distance(sample: OverlaySample, pointer: FixtureOverlay, target: tuple[float, float] | None = None) -> float:
    """真实指针或后台控件的已核验中心应位于透明窗口的热点。"""
    x, y = target if target is not None else (sample.cursorX, sample.cursorY)
    return max(abs(pointer.x + 48 - x), abs(pointer.y + 48 - y))


def matching_panel_ids(sample: OverlaySample, target: tuple[float, float] | None = None) -> set[int] | None:
    """每块屏幕各有一个泛光面板，全桌面共享一个跟随指针。"""
    visible = [item for item in sample.windows if item.visible]
    if not sample.displays or len(visible) != len(sample.displays) + 1 or any(item.alpha <= 0.5 for item in visible):
        return None
    cursors = cursor_candidates(sample)
    if len(cursors) != 1 or pointer_distance(sample, cursors[0], target) >= 2:
        return None
    found = {cursors[0].id}
    for screen in sample.displays:
        glow = next((item for item in visible if item.id not in found
                     and abs(item.x - screen.x) <= 1 and abs(item.y - screen.y) <= 1
                     and abs(item.width - screen.width) <= 1 and abs(item.height - screen.height) <= 1), None)
        if glow is None:
            return None
        found.add(glow.id)
    return found


def activity_panels(sample: OverlaySample, target: tuple[float, float] | None = None) -> set[int]:
    """活动中的每次采样都必须满足完整几何，不能依赖重试掩盖中途的闪烁。"""
    panels = matching_panel_ids(sample, target)
    assert panels is not None, sample
    return panels


@pytest.mark.anyio
async def test_macos_panel_readiness_requires_complete_geometry_before_returning() -> None:
    screens = [ScreenFrame(x=0, y=0, width=1920, height=1080, usableTop=28),
               ScreenFrame(x=-1440, y=20, width=1440, height=900, usableTop=48)]

    def panel(identifier: int, x: int, y: int, width: int, height: int) -> FixtureOverlay:
        return FixtureOverlay(id=identifier, x=x, y=y, width=width, height=height, visible=True, alpha=1, title="")

    windows = [panel(1, 0, 0, 1920, 1080), panel(2, -1440, 20, 1440, 900), panel(3, 100, 200, 96, 96)]
    ready = OverlaySample(windows=windows, displays=screens, reduceMotion=False, cursorX=148, cursorY=248, frontmostPID=1)
    incomplete = []
    for index, update in [(1, {"width": 1438}), (0, {"y": 2}), (1, {"alpha": 0.5}),
                          (2, {"width": 48, "height": 48}), (2, {"x": 102}), (1, {"id": 3})]:
        partial = windows.copy()
        partial[index] = partial[index].model_copy(update=update)
        sample = ready.model_copy(update={"windows": partial})
        assert matching_panel_ids(sample) is None
        incomplete.append(sample)
    fixture = MacWindow(AsyncMock(spec=asyncio.subprocess.Process))
    with patch.object(fixture, "overlays", new_callable=AsyncMock, side_effect=[*incomplete, ready]) as samples:
        assert await fixture.wait_for_panels(1, active=True) is ready
        assert samples.await_count == len(incomplete) + 1
    assert activity_panels(ready) == {1, 2, 3}
    virtual = ready.model_copy(update={"cursorX": 720, "cursorY": 960})
    assert matching_panel_ids(virtual) is None
    assert activity_panels(virtual, (148, 248)) == {1, 2, 3}
    for extra in (panel(4, 895, 37, 130, 36), panel(4, -785, 57, 130, 36)):
        assert matching_panel_ids(ready.model_copy(update={"windows": windows + [extra]})) is None


@dataclass(frozen=True)
class PreviewPixels:
    edge: bytes
    interior: bytes
    green: bytes


def preview_pixels(glow: FixtureOverlay, top_inset: float) -> PreviewPixels:
    """按窗口身份单独采样可捕获的预览，不读取背景桌面。"""
    assert glow.id > 0
    with ImageGrab.grab(window=glow.id) as image:
        opacity = image.getchannel("A")
        width, height = opacity.size
        check_primary_light(image, width / glow.width, top_inset)
        assert opacity.crop((width // 3, height // 3, 2 * width // 3, 2 * height // 3)).getbbox() is None

        def ring(channel: Image.Image, distance: float) -> bytes:
            """以逻辑点指定采样深度，兼容 Retina 与普通显示器。"""
            inset = round(distance * width / glow.width)
            return b"".join(channel.crop(region).tobytes() for region in (
                (inset, inset, width - inset, inset + 1),
                (width - inset - 1, inset, width - inset, height - inset),
                (inset, height - inset - 1, width - inset, height - inset),
                (inset, inset, inset + 1, height - inset),
            ))

        edge = ring(opacity, 3)
        interior = ring(opacity, min(86, 0.07 * min(glow.width, glow.height)))
        green = ring(image.getchannel("G"), 12)
        # 两个局部光斑在顶点间允许完全透出背景，四边均须有亮部且不能形成实线。
        inset = round(3 * width / glow.width)
        for side in (opacity.crop((0, inset, width, inset + 1)),
                     opacity.crop((0, height - inset - 1, width, height - inset)),
                     opacity.crop((inset, 0, inset + 1, height)),
                     opacity.crop((width - inset - 1, 0, width - inset, height))):
            low, high = side.getextrema()
            assert 120 <= high < 245 and high - low >= 40
        assert max(interior) >= 45 and max(interior) - min(interior) >= 20
    return PreviewPixels(edge, interior, green)


async def preview_pointer(
    fixture: MacWindow, pid: int, pointer: FixtureOverlay, *, faded: bool, flipped: bool = False,
) -> bytes:
    assert pointer.id > 0
    encoded = (await fixture.exchange(f"pointer {pid} {pointer.id}")).strip()
    assert encoded, "ScreenCaptureKit did not return the preview pointer window"
    with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as image:
        assert image.width == image.height and image.width >= pointer.width
        alpha = image.getchannel("A")
        if faded:
            assert 187 <= alpha.getextrema()[1] <= 194
        else:
            scale = image.width / pointer.width

            def patch(x0: int, y0: int, x1: int, y1: int) -> Image.Image:
                if flipped:
                    x0, x1 = -x1, -x0
                return alpha.crop((round((48 + x0) * scale), round((48 + y0) * scale),
                                   round((48 + x1) * scale), round((48 + y1) * scale)))

            def coverage(x0: int, y0: int, x1: int, y1: int) -> float:
                area = patch(x0, y0, x1, y1)
                return sum(area.histogram()[161:]) / (area.width * area.height)

            assert coverage(-2, -2, 3, 3) > 0.08  # 嘴尖
            assert coverage(4, 0, 16, 14) > 0.75  # 玻璃燕子主体
            assert coverage(20, -8, 29, -4) > 0.30  # 静止时处于展翼帧
            assert coverage(-12, -4, -5, 4) == 0  # 嘴尖外侧不能叠加圆环
            assert patch(-14, -14, -10, -10).getbbox() is None
        return image.tobytes()


@pytest.fixture
async def macos_session(macos_executable: Path) -> typing.AsyncIterator[DesktopSidecarSession]:
    """新建具备真实权限的会话，退出时回收原生输入资源。"""
    session = await create_desktop_session(macos_executable, platform="darwin")
    try:
        if not session.capabilities.input_supported or not session.capabilities.capture_supported:
            pytest.skip("Requires Accessibility, Screen Recording and Input Monitoring for the responsible host")
        yield session
    finally:
        await session.close()


@pytest.fixture
async def system_session(macos_executable: Path) -> typing.AsyncIterator[DesktopSidecarSession]:
    """单独验证驱动的系统指针通道和物理按键释放守护。"""
    session = await DesktopSidecarSession.start((str(macos_executable),), expected_platform="macos")
    try:
        if not session.capabilities.input_supported or not session.capabilities.capture_supported:
            pytest.skip("Requires Accessibility, Screen Recording and Input Monitoring for the responsible host")
        yield session
    finally:
        await session.close()


@asynccontextmanager
async def fixture_window(repository_root: Path) -> typing.AsyncIterator[MacWindow]:
    """创建独立 AppKit 夹具，并在断言失败时同样回收进程。"""
    executable = repository_root / ".cache/cua-macos-fixture/release/desktop-fixture"
    assert executable.is_file(), "Build tests/fixtures/cua_macos first"
    process = await asyncio.create_subprocess_exec(str(executable), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        assert process.stdout is not None
        assert FixtureState.model_validate_json(await asyncio.wait_for(process.stdout.readline(), 5)).ready
        yield MacWindow(process)
    finally:
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.wait_for(process.communicate(), 5)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()


@pytest.fixture
async def macos_window(repository_root: Path) -> typing.AsyncIterator[MacWindow]:
    """在可用的真实桌面会话中创建目标窗口。"""
    async with fixture_window(repository_root) as window:
        yield window


async def find_macos_fixture(session: DesktopSidecarSession, fixture: MacWindow) -> DesktopWindow:
    """等待 AppKit 启动完成，连续两次枚举确认同一窗口引用后再开始操作。"""
    previous: str | None = None
    for _ in range(30):
        listing = await session.list_windows()
        window = next((item for item in listing.windows if item.pid == fixture.process.pid and item.title == "CUA macOS Fixture"), None)
        if window is not None and window.reference == previous:
            return window
        previous = window.reference if window else None
        await asyncio.sleep(0.1)
    pytest.fail("Native window enumeration did not find the AppKit fixture")


async def read_only_fixture(executable: Path, fixture: MacWindow) -> DesktopSidecarSession:
    """绑定夹具自己的窗口号和进程启动时间，不争用可见控制权。"""
    window, started = map(int, (await fixture.exchange("identity")).split())
    return await DesktopSidecarSession.start(
        (str(executable), "--read-only-window", str(fixture.process.pid), str(window), str(started)),
        expected_platform="macos",
    )


@pytest.mark.anyio
async def test_macos_background_actions_preserve_foreground_focus_and_pointer(
    macos_session: DesktopSidecarSession, macos_window: MacWindow, repository_root: Path,
) -> None:
    session, target = macos_session, macos_window
    await target.state("blur_entry")
    async with fixture_window(repository_root) as foreground:
        await foreground.state("move")
        front = await find_macos_fixture(session, foreground)
        await session.activate(front.reference)
        await foreground.state("focus_entry")
        assert (await find_macos_fixture(session, foreground)).foreground
        background = await find_macos_fixture(session, target)
        assert not background.foreground
        focused = await session.observe(front.reference, screenshot=False)
        assert next(node for node in focused.controls if node.automation_id == "entry").focused
        initial = await foreground.wait_for_panels(session._process.pid, active=True)
        assert initial.frontmostPID == foreground.process.pid
        panels = activity_panels(initial)
        for text in ("后台🙂 text", ""):
            observation = await session.observe(background.reference, screenshot=False)
            entry = next(node for node in observation.controls if node.automation_id == "entry")
            assert not entry.focused and entry.actions == ("set_value",)
            result = await session.input(DesktopInput(background.reference, observation.reference, DesktopSetValue(entry.index, text)))
            assert result.events_submitted == 1 and result.requires_observation and result.effect == "confirmed"
            assert (await target.state()).text == text
            with pytest.raises(DesktopError) as consumed:
                await session.validate_observation(background.reference, observation.reference)
            assert consumed.value.code == "stale_observation"
            assert (await foreground.overlays(session._process.pid)).frontmostPID == foreground.process.pid
        observation = await session.observe(background.reference, screenshot=False)
        button = next(node for node in observation.controls if node.automation_id == "increment")
        assert button.actions == ("invoke",)
        command = DesktopInput(background.reference, observation.reference, DesktopInvoke(button.index))
        invoked = await session.input(command)
        assert invoked.events_submitted == 1 and invoked.requires_observation and invoked.effect == "unverifiable"
        assert button.bounds is not None
        center = (observation.bounds.x + button.bounds.x + button.bounds.width / 2,
                  observation.bounds.y + button.bounds.y + button.bounds.height / 2)
        after = await foreground.wait_for_panels(session._process.pid, active=True, target=center)
        assert activity_panels(after, center) == panels
        assert (after.frontmostPID, after.cursorX, after.cursorY) == (initial.frontmostPID, initial.cursorX, initial.cursorY)
        with pytest.raises(DesktopError) as replay:
            await session.input(command)
        assert replay.value.code == "stale_observation"
        for _ in range(50):
            state = await target.state()
            if state.count:
                break
            await asyncio.sleep(0.02)
        assert state.count == 1 and not state.heldButtons and not state.heldKeys
        assert all(event.sourcePID != session._process.pid for event in state.events)
        after = await foreground.overlays(session._process.pid)
        assert activity_panels(after, center) == panels
        assert (after.frontmostPID, after.cursorX, after.cursorY) == (initial.frontmostPID, initial.cursorX, initial.cursorY)
        assert not (await find_macos_fixture(session, target)).foreground
        assert (await find_macos_fixture(session, foreground)).foreground
        focused = await session.observe(front.reference, screenshot=False)
        assert next(node for node in focused.controls if node.automation_id == "entry").focused
        assert not (await foreground.state()).text


@pytest.mark.anyio
async def test_macos_semantic_actions_reject_protected_and_unadvertised_targets(
    macos_session: DesktopSidecarSession, macos_window: MacWindow,
) -> None:
    session, fixture = macos_session, macos_window
    window = await find_macos_fixture(session, fixture)
    for identifier in ("secret", "readonly", "increment", "entry"):
        observation = await session.observe(window.reference, screenshot=False)
        target = next(node for node in observation.controls if node.automation_id == identifier)
        assert all("protected fixture value" not in item.name for item in observation.controls)
        if identifier == "secret":
            assert target.password and not target.name and not target.actions
        elif identifier == "readonly":
            assert not target.actions
        operation = DesktopInvoke(target.index) if identifier == "entry" else DesktopSetValue(target.index, "private text")
        with pytest.raises(DesktopError) as rejected:
            await session.input(DesktopInput(window.reference, observation.reference, operation))
        assert rejected.value.code == "input_rejected" and "private text" not in rejected.value.detail
        with pytest.raises(DesktopError) as consumed:
            await session.validate_observation(window.reference, observation.reference)
        assert consumed.value.code == "stale_observation"
    result = await fixture.state()
    assert result.count == 0 and not result.text


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["concurrent_edit", "disable_button", "replace_button"])
async def test_macos_semantic_actions_reject_changed_value_or_control(
    macos_session: DesktopSidecarSession, macos_window: MacWindow, change: str,
) -> None:
    session, fixture = macos_session, macos_window
    await fixture.state("blur_entry")
    window = await find_macos_fixture(session, fixture)
    observation = await session.observe(window.reference, screenshot=False)
    editing = change == "concurrent_edit"
    identifier = "entry" if editing else "increment"
    target = next(node for node in observation.controls if node.automation_id == identifier)
    assert target.actions == (("set_value",) if editing else ("invoke",))
    operation = DesktopSetValue(target.index, "private replacement") if editing else DesktopInvoke(target.index)
    await fixture.state(change)
    with pytest.raises(DesktopError) as changed:
        await session.input(DesktopInput(window.reference, observation.reference, operation))
    assert changed.value.code == "window_changed"
    assert "external edit" not in changed.value.detail and "private replacement" not in changed.value.detail
    with pytest.raises(DesktopError) as consumed:
        await session.validate_observation(window.reference, observation.reference)
    assert consumed.value.code == "stale_observation"
    result = await fixture.state()
    assert result.count == 0 and result.text == ("external edit" if editing else "")
    current = await session.observe(window.reference, screenshot=False)
    live = next(node for node in current.controls if node.automation_id == identifier)
    if change == "disable_button":
        assert not live.enabled and not live.actions
    else:
        assert live.actions == target.actions and live.bounds == target.bounds and live.name == target.name


@pytest.mark.anyio
async def test_macos_semantic_actions_respect_exclusive_lease(
    macos_session: DesktopSidecarSession, macos_window: MacWindow, macos_executable: Path,
) -> None:
    session, fixture = macos_session, macos_window
    window = await find_macos_fixture(session, fixture)
    observation = await session.observe(window.reference, screenshot=False)
    button = next(node for node in observation.controls if node.automation_id == "increment")
    command = DesktopInput(window.reference, observation.reference, DesktopInvoke(button.index))
    async with native_process(macos_executable, guard=True) as owner:
        assert owner.stdin is not None and owner.stdout is not None
        owner.stdin.write(b"begin 1\n")
        await owner.stdin.drain()
        assert await asyncio.wait_for(owner.stdout.readline(), 2) == b"ok\n"
        with pytest.raises(DesktopError) as busy:
            await session.input(command)
        assert busy.value.code == "desktop_busy"
    with pytest.raises(DesktopError) as consumed:
        await session.input(command)
    assert consumed.value.code == "stale_observation"
    assert (await fixture.state()).count == 0


@pytest.mark.anyio
@pytest.mark.parametrize("kind", ["press_key", "type_text"])
async def test_macos_keyboard_rejects_focus_transfer_inside_the_same_window(
    macos_session: DesktopSidecarSession, macos_window: MacWindow, kind: str,
) -> None:
    session, fixture = macos_session, macos_window
    window = await find_macos_fixture(session, fixture)
    await session.activate(window.reference)
    await fixture.state("focus_entry")
    observed = await session.observe(window.reference, screenshot=False)
    assert next(node for node in observed.controls if node.automation_id == "entry").focused
    await fixture.state("focus_other")
    operation = DesktopKey(("A",)) if kind == "press_key" else DesktopText("must not appear")
    with pytest.raises(DesktopError) as changed:
        await session.input(DesktopInput(window.reference, observed.reference, operation))
    assert changed.value.code == "focus_changed"
    with pytest.raises(DesktopError) as consumed:
        await session.validate_observation(window.reference, observed.reference)
    assert consumed.value.code == "stale_observation"
    state = await fixture.state()
    assert not state.text and not state.otherText and not state.heldKeys
    assert all(event.sourcePID != session._process.pid for event in state.events)
    assert (await find_macos_fixture(session, fixture)).foreground


@pytest.mark.anyio
async def test_macos_tab_can_advance_focus_but_transferring_during_typing_interrupts_remaining_text(
    macos_session: DesktopSidecarSession, macos_window: MacWindow,
) -> None:
    session, fixture = macos_session, macos_window
    window = await find_macos_fixture(session, fixture)
    await session.activate(window.reference)
    await fixture.state("focus_entry")
    observed = await session.observe(window.reference, screenshot=False)
    assert next(node for node in observed.controls if node.automation_id == "entry").focused
    tab = await session.input(DesktopInput(window.reference, observed.reference, DesktopKey(("TAB",))))
    assert tab.events_submitted == 2 and tab.effect == "unverifiable"
    changed = await session.observe(window.reference, screenshot=False)
    assert next(node for node in changed.controls if node.automation_id == "other").focused
    await fixture.state("focus_entry")
    await fixture.state("transfer_on_edit")
    refreshed = await session.observe(window.reference, screenshot=False)
    text = "x" * 32
    with pytest.raises(DesktopError) as interrupted:
        await session.input(DesktopInput(window.reference, refreshed.reference, DesktopText(text)))
    assert interrupted.value.code == "input_interrupted"
    result = await fixture.state()
    assert result.text and len(result.text) < len(text) and not result.otherText and not result.heldKeys
    with pytest.raises(DesktopError) as stopped:
        await session.validate_observation(window.reference, refreshed.reference)
    assert stopped.value.code == "input_stopped"
    assert await session.end_activity() is True
    with pytest.raises(DesktopError) as consumed:
        await session.validate_observation(window.reference, refreshed.reference)
    assert consumed.value.code == "stale_observation"


@pytest.mark.anyio
async def test_macos_continuous_activity_ends_on_idle_escape_or_explicit_end(
    system_session: DesktopSidecarSession, macos_window: MacWindow,
) -> None:
    session, fixture = system_session, macos_window
    pid = session._process.pid
    await fixture.wait_for_panels(pid, active=False)
    window = await find_macos_fixture(session, fixture)
    panels = activity_panels(await fixture.wait_for_panels(pid, active=True))
    await session.activate(window.reference)
    assert activity_panels(await fixture.wait_for_panels(pid, active=True)) == panels
    observation = await session.observe(window.reference, screenshot=True)
    assert observation.image is not None
    center = DesktopPoint(round(observation.image.width * 0.5), round(observation.image.height * 0.75))
    await session.input(DesktopInput(window.reference, observation.reference, DesktopMove(center, 120)))
    observation = await session.observe(window.reference, screenshot=False)
    await session.validate_observation(window.reference, observation.reference)
    target = await trial_mouse_motion(fixture, pid)
    await asyncio.sleep(0.3)
    assert activity_panels(await fixture.overlays(pid), target) == panels
    await session.input(DesktopInput(window.reference, observation.reference, DesktopKey(("ESC",))))
    fresh = await session.observe(window.reference, screenshot=False)
    assert activity_panels(await fixture.wait_for_panels(pid, active=True, target=target), target) == panels
    assert await session.end_activity() is False
    await fixture.wait_for_panels(pid, active=False)
    with pytest.raises(DesktopError) as stale:
        await session.validate_observation(window.reference, fresh.reference)
    assert stale.value.code == "stale_observation"

    resumed = await session.observe(window.reference, screenshot=False)
    activity_panels(await fixture.wait_for_panels(pid, active=True))
    await fixture.state("escape")
    await fixture.wait_for_panels(pid, active=False)
    with pytest.raises(DesktopError) as blocked:
        await session.list_windows()
    assert blocked.value.code == "input_stopped"
    with pytest.raises(DesktopError) as blocked:
        await session.input(DesktopInput(window.reference, resumed.reference, DesktopText("must not appear")))
    assert blocked.value.code == "input_stopped"
    await fixture.wait_for_panels(pid, active=False)
    assert await session.end_activity() is True
    assert await session.end_activity() is False
    with pytest.raises(DesktopError) as stale:
        await session.validate_observation(window.reference, resumed.reference)
    assert stale.value.code == "stale_observation"
    await session.observe(window.reference, screenshot=False)
    activity_panels(await fixture.wait_for_panels(pid, active=True))


async def trial_mouse_motion(fixture: MacWindow, pid: int) -> tuple[float, float]:
    """用户移开系统鼠标后，面板必须留在上次操作的落点。"""
    previous = await fixture.overlays(pid)
    original = cursor_panel(previous)
    target = previous.cursorX, previous.cursorY
    assert pointer_distance(previous, original) < 2
    await fixture.state("move_away")
    for _ in range(40):
        sample = await fixture.overlays(pid)
        pointer = cursor_panel(sample)
        assert pointer.id == original.id and pointer.width == original.width
        if abs(sample.cursorX - previous.cursorX) > 14 and pointer_distance(sample, pointer, target) < 2:
            return target
        await asyncio.sleep(0.01)
    pytest.fail("The feedback did not stay at the original target as the cursor moved away")


@pytest.mark.anyio
async def test_macos_window_pointer_is_independent_during_move_click_drag_and_scroll(
    macos_session: DesktopSidecarSession, macos_window: MacWindow,
) -> None:
    session, fixture = macos_session, macos_window
    pid = session._process.pid
    window = await find_macos_fixture(session, fixture)
    await session.activate(window.reference)
    state = await session.observe(window.reference, screenshot=True)
    assert state.image is not None
    start = DesktopPoint(round(state.image.width * 0.2), round(state.image.height * 0.8))
    end = DesktopPoint(round(state.image.width * 0.6), start.y)
    initial = await fixture.overlays(pid)
    user = initial.cursorX, initial.cursorY
    trace = MotionSample.model_validate_json(await fixture.exchange(f"motion {pid}"))
    assert trace.listening and not trace.timestamps
    await session.input(DesktopInput(window.reference, state.reference, DesktopMove(start, 0)))
    for op in (DesktopMove(end, 650), DesktopDrag(end, start, 650), DesktopScroll(start, 1, 2)):
        state = await session.observe(window.reference, screenshot=True)
        command = DesktopInput(window.reference, state.reference, op)
        active = asyncio.create_task(session.input(command))
        positions = set()
        moved = False
        try:
            while not active.done():
                sample = await fixture.overlays(pid)
                assert (sample.cursorX, sample.cursorY) == user
                positions.add(cursor_panel(sample).x)
                if isinstance(op, DesktopDrag) and len(positions) > 3 and not moved:
                    await fixture.state("move_away")
                    for _ in range(30):
                        sample = await fixture.overlays(pid)
                        if (sample.cursorX, sample.cursorY) != user:
                            break
                        await asyncio.sleep(0.005)
                    assert abs(sample.cursorX - user[0]) == 32
                    user = sample.cursorX, sample.cursorY
                    moved = True
                await asyncio.sleep(0.01)
            assert (await active).events_submitted > 0
        finally:
            if not active.done():
                active.cancel()
                await asyncio.gather(active, return_exceptions=True)
        if not isinstance(op, DesktopScroll):
            assert len(positions) > 6 and max(positions) - min(positions) > window.bounds.width * 0.35
        if isinstance(op, DesktopDrag):
            assert moved
    state = await session.observe(window.reference, screenshot=False)
    button = next(node for node in state.controls if node.automation_id == "increment")
    await session.input(DesktopInput(window.reference, state.reference, DesktopClick(button.index, "left", 1)))
    final = await fixture.overlays(pid)
    assert (final.cursorX, final.cursorY) == user
    result = await fixture.state()
    assert result.count == 1 and result.drags > 0 and result.scrolls > 0
    assert not result.heldButtons and not result.heldKeys
    trace = MotionSample.model_validate_json(await fixture.exchange("motion"))
    assert trace.listening and not trace.timestamps, "The driver submitted global mouse moves"
    assert all(event.sourcePID != pid for event in result.events), "Window input reached the global event tap"
    print(f"Independent pointer: clicks={result.count}, drag events={result.drags}, scrolls={result.scrolls}")


@pytest.mark.anyio
async def test_macos_cursor_feedback_size_hotspot_reuse_and_cleanup(
    system_session: DesktopSidecarSession, macos_window: MacWindow,
) -> None:
    session, fixture = system_session, macos_window
    window = await find_macos_fixture(session, fixture)
    initial = await fixture.wait_for_panels(session._process.pid, active=True)
    pointer_id = cursor_panel(initial).id
    panels = activity_panels(initial)
    await session.activate(window.reference)
    sizes: list[float] = []
    for size in ("small", "large", "small"):
        await fixture.state(size)
        window = await find_macos_fixture(session, fixture)
        state = await session.observe(window.reference, screenshot=True)
        assert state.image is not None
        cursor = await fixture.overlays(session._process.pid)
        assert activity_panels(cursor) == panels
        fraction = 0.3 if cursor.cursorX > window.bounds.x + window.bounds.width * 0.5 else 0.7
        target = DesktopPoint(round(state.image.width * fraction), round(state.image.height * 0.7))
        active = asyncio.create_task(session.input(DesktopInput(window.reference, state.reference, DesktopMove(target, 1200))))
        widths, positions = [], []
        destination = (window.bounds.x + target.x * window.bounds.width / state.image.width,
                       window.bounds.y + target.y * window.bounds.height / state.image.height)
        span = max(abs(destination[0] - cursor.cursorX), abs(destination[1] - cursor.cursorY))
        distances = []
        try:
            while not active.done():
                sample = await fixture.overlays(session._process.pid)
                assert {item.id for item in sample.windows if item.visible and item.alpha > 0.5} == panels
                assert sample.frontmostPID == fixture.process.pid
                pointer = cursor_panel(sample)
                assert pointer.id == pointer_id
                widths.append(pointer.width)
                positions.append((pointer.x, pointer.y))
                distances.append(pointer_distance(sample, pointer))
                await asyncio.sleep(0.01)
            assert (await active).events_submitted > 0
        finally:
            if not active.done():
                active.cancel()
                await asyncio.gather(active, return_exceptions=True)
        assert len(set(positions)) >= 3
        assert widths and all(abs(width - 96) <= 1 for width in widths)
        # 允许窗口合成和系统鼠标采样相差几帧，但不能提前飞向终点或停在起点。
        p95 = statistics.quantiles(distances, n=100, method="inclusive")[94]
        print(f"move: span={span:.1f} pt, samples={len(distances)}, p95={p95:.1f} pt, max={max(distances):.1f} pt")
        assert p95 <= 2 + span * 0.06 and max(distances) <= 2 + span * 0.15
        sizes.append(sorted(widths)[len(widths) // 2])
        idle = await fixture.wait_for_panels(session._process.pid, active=True)
        assert activity_panels(idle) == panels
        assert cursor_panel(idle).width == sizes[-1]
    assert sizes == [96, 96, 96], sizes
    await session.close()
    assert not (await fixture.overlays(session._process.pid)).windows


@pytest.mark.anyio
async def test_macos_click_feedback_does_not_precede_physical_motion(
    system_session: DesktopSidecarSession, macos_window: MacWindow,
) -> None:
    """从远端点击计数按钮，确认燕子与鼠标一起出发，按钮仅执行一次。"""
    session, fixture = system_session, macos_window
    pid = session._process.pid
    window = await find_macos_fixture(session, fixture)
    await session.activate(window.reference)
    state = await session.observe(window.reference, screenshot=True)
    assert state.image is not None
    button = next(node for node in state.controls if node.automation_id == "increment")
    assert button.bounds is not None
    fraction = 0.85 if button.bounds.x < window.bounds.width / 2 else 0.15
    start = DesktopPoint(round(state.image.width * fraction), round(state.image.height * 0.7))
    await session.input(DesktopInput(window.reference, state.reference, DesktopMove(start, 0)))
    state = await session.observe(window.reference, screenshot=False)
    button = next(node for node in state.controls if node.automation_id == "increment")
    assert button.bounds is not None
    target_x = state.bounds.x + button.bounds.x + button.bounds.width / 2
    initial = await fixture.wait_for_panels(pid, active=True)
    span = target_x - initial.cursorX
    assert abs(span) > 120
    command = DesktopInput(window.reference, state.reference, DesktopClick(button.index, "left", 1))
    active = asyncio.create_task(session.input(command))
    samples = []
    try:
        while not active.done():
            sample = await fixture.overlays(pid)
            panel = cursor_panel(sample)
            samples.append(((sample.cursorX - initial.cursorX) / span, (panel.x + 48 - initial.cursorX) / span))
            await asyncio.sleep(0.004)
        assert (await active).events_submitted >= 2
    finally:
        if not active.done():
            active.cancel()
            await asyncio.gather(active, return_exceptions=True)
    assert any(0.1 < x < 0.9 for x, _ in samples), samples
    lead = max(tip - x for x, tip in samples)
    print(f"click: span={abs(span):.1f} pt, samples={len(samples)}, max lead={lead:.1%}")
    assert lead < 0.2, samples
    assert any(0.05 < tip < 0.95 for _, tip in samples), samples
    final = await fixture.wait_for_panels(pid, active=True)
    assert abs(final.cursorX - target_x) < 2
    assert (await fixture.state()).count == 1


@pytest.mark.anyio
async def test_macos_pointer_motion_cadence(
    system_session: DesktopSidecarSession, macos_window: MacWindow,
) -> None:
    """分开统计提交速率和 Quartz 事件时间戳，排除观察、守护进程启停及屏幕刷新耗时。"""
    session, fixture = system_session, macos_window
    window = await find_macos_fixture(session, fixture)
    await session.activate(window.reference)
    await fixture.wait_for_panels(session._process.pid, active=True)
    duration_ms = 1200
    rates: list[float] = []
    p95_gaps: list[float] = []
    for fraction in (0.75, 0.25, 0.75):
        state = await session.observe(window.reference, screenshot=True)
        assert state.image is not None
        target = DesktopPoint(round(state.image.width * fraction), round(state.image.height * 0.7))
        initial = MotionSample.model_validate_json(await fixture.exchange(f"motion {session._process.pid}"))
        assert initial.listening and not initial.timestamps, "The fixture needs Input Monitoring to measure Quartz events"
        result = await session.input(DesktopInput(window.reference, state.reference, DesktopMove(target, duration_ms)))
        sample = initial
        for _ in range(20):
            sample = MotionSample.model_validate_json(await fixture.exchange("motion"))
            assert sample.listening
            if len(sample.timestamps) >= result.events_submitted:
                break
            await asyncio.sleep(0.01)
        samples = sample.timestamps
        assert 3 <= len(samples) <= result.events_submitted <= 145
        gaps = [(b - a) / 1_000_000 for a, b in zip(samples, samples[1:])]
        assert min(gaps) > 0 and 0.95 * duration_ms <= sum(gaps) <= 1.05 * duration_ms
        rate = 1000 * len(gaps) / sum(gaps)
        p95 = statistics.quantiles(gaps, n=100, method="inclusive")[94]
        submitted_hz = (result.events_submitted - 1) * 1000 / duration_ms
        print(f"macOS movement: submitted={result.events_submitted} ({submitted_hz:.2f} Hz), observed={len(samples)}, "
              f"Quartz={rate:.2f} Hz, P95 gap={p95:.2f} ms")
        rates.append(rate)
        p95_gaps.append(p95)
    # 三次中位数容许 5% 调度损耗，同时限制长间隔，避免靠成批补发弥补停顿。
    assert statistics.median(rates) >= 120 * 0.95, rates
    assert statistics.median(p95_gaps) <= 2 * 1000 / 120, p95_gaps


@pytest.mark.anyio
async def test_macos_blocking_and_click_through_panels(
    macos_session: DesktopSidecarSession, macos_window: MacWindow,
) -> None:
    session, fixture = macos_session, macos_window
    window = await find_macos_fixture(session, fixture)
    await session.activate(window.reference)
    panels = activity_panels(await fixture.wait_for_panels(session._process.pid, active=True))
    await fixture.state("block")
    state = await session.observe(window.reference, screenshot=False)
    button = next(control for control in state.controls if control.automation_id == "increment")
    with pytest.raises(DesktopError) as blocked:
        await session.input(DesktopInput(window.reference, state.reference, DesktopClick(button.index, "left", 1)))
    assert blocked.value.code == "target_obscured"
    assert activity_panels(await fixture.overlays(session._process.pid)) == panels
    result = await fixture.state()
    assert result.count == 0 and result.blockerClicks == 0
    await fixture.state("through")
    state = await session.observe(window.reference, screenshot=False)
    button = next(control for control in state.controls if control.automation_id == "increment")
    await session.input(DesktopInput(window.reference, state.reference, DesktopClick(button.index, "left", 1)))
    result = await fixture.state()
    assert result.count == 1 and result.blockerClicks == 0
    assert not result.heldButtons and not result.heldKeys
    assert button.bounds is not None
    center = (state.bounds.x + button.bounds.x + button.bounds.width / 2,
              state.bounds.y + button.bounds.y + button.bounds.height / 2)
    assert activity_panels(await fixture.wait_for_panels(session._process.pid, active=True, target=center), center) == panels
    await asyncio.sleep(0.85)
    assert activity_panels(await fixture.overlays(session._process.pid), center) == panels


@pytest.mark.anyio
@pytest.mark.parametrize("ending", ["complete", "move_cursor", "target_changed", "cancel", "eof", "kill", "escape"])
async def test_macos_drag_release_and_interruption(
    system_session: DesktopSidecarSession, macos_window: MacWindow, ending: str,
) -> None:
    session, fixture = system_session, macos_window
    window = await find_macos_fixture(session, fixture)
    await session.activate(window.reference)
    state = await session.observe(window.reference, screenshot=True)
    assert state.image is not None
    start = DesktopPoint(round(state.image.width * 0.2), round(state.image.height * 0.8))
    end = DesktopPoint(round(state.image.width * 0.6), start.y)
    panels = activity_panels(await fixture.wait_for_panels(session._process.pid, active=True))
    active = asyncio.create_task(session.input(DesktopInput(window.reference, state.reference, DesktopDrag(start, end, 1200))))
    try:
        for _ in range(100):
            if (await fixture.state()).heldButtons:
                break
            if active.done():
                await active
                pytest.fail("Drag completed without a held mouse button sample")
            await asyncio.sleep(0.01)
        else:
            pytest.fail("Drag never held its mouse button")
        during = await fixture.overlays(session._process.pid)
        assert {item.id for item in during.windows if item.visible and item.alpha > 0.5} == panels
        assert during.frontmostPID == fixture.process.pid
        if ending == "cancel":
            active.cancel()
            with pytest.raises(asyncio.CancelledError):
                await active
        elif ending in {"eof", "kill", "escape"}:
            if ending == "kill":
                session._process.kill()
            elif ending == "eof":
                assert session._process.stdin is not None
                session._process.stdin.close()
            else:
                await fixture.state("escape")
            with pytest.raises(DesktopError) as interrupted:
                await active
            if ending == "escape":
                assert interrupted.value.code == "user_interrupted"
                await fixture.wait_for_panels(session._process.pid, active=False)
                with pytest.raises(DesktopError) as stopped:
                    await session.observe(window.reference, screenshot=False)
                assert stopped.value.code == "input_stopped"
                assert await session.end_activity() is True
        elif ending == "target_changed":
            await fixture.state("move")
            with pytest.raises(DesktopError) as interrupted:
                await active
            assert interrupted.value.code == "input_interrupted"
            assert activity_panels(await fixture.wait_for_panels(session._process.pid, active=True)) == panels
        else:
            if ending == "move_cursor":
                await fixture.state("move_cursor")
            assert (await active).events_submitted > 2
            result = await fixture.state()
            assert result.drags > 0
            assert not result.heldKeys and not result.heldButtons, result
            assert activity_panels(await fixture.wait_for_panels(session._process.pid, active=True)) == panels
            state = await session.observe(window.reference, screenshot=True)
            result = await fixture.state()
            assert not result.heldKeys and not result.heldButtons, result
            await session.input(DesktopInput(window.reference, state.reference, DesktopScroll(end, 1, 2)))
            assert (await fixture.state()).scrolls > 0
            assert activity_panels(await fixture.wait_for_panels(session._process.pid, active=True)) == panels
        for _ in range(100):
            result = await fixture.state()
            if not result.heldButtons and not result.heldKeys:
                break
            await asyncio.sleep(0.02)
        assert not result.heldButtons and not result.heldKeys
        await session.close()
        assert not (await fixture.overlays(session._process.pid)).windows
    finally:
        if not active.done():
            active.cancel()
            await asyncio.gather(active, return_exceptions=True)


@pytest.mark.anyio
async def test_macos_native_js_observation_and_reset(
    macos_executable: Path, macos_window: MacWindow, tmp_path: Path,
) -> None:
    sessions: list[DesktopSidecarSession] = []

    async def factory() -> DesktopSidecarSession:
        """将真实 Mac 进程交给生产 Harness 管理。"""
        session = await create_desktop_session(macos_executable, platform="darwin")
        sessions.append(session)
        return session

    async with computer_harness(tmp_path, factory) as harness:
        outcome = await harness.execute(f"""
            var listing = await host.tool('computer', {{action:'list_windows'}});
            var windowRef = listing.data.windows.find(w => w.pid === {macos_window.process.pid}).window;
            var observation = await host.tool('computer', {{action:'observe', window:windowRef, screenshot:true}});
            console.log(JSON.stringify(observation.data));
            await host.emitImage(observation);
            await host.tool('computer', {{action:'validate_observation', window:windowRef, observation:observation.data.observation}});
        """, "call_macos_observe")
        assert outcome.result.ok, outcome.result.fields
        metadata = json.loads(outcome.result.fields["data"]["output"])
        assert metadata["coordinateSpace"] == "logical_screen_points"
        assert metadata["tree"]["error"] is None
        assert any(node["automationId"] == "increment" for node in metadata["tree"]["nodes"])
        attachment = outcome.result.fields["attachments"][0]
        with Image.open(io.BytesIO(base64.b64decode(attachment["data_url"].split(",", 1)[1]))) as screenshot:
            assert screenshot.size == (metadata["image"]["width"], metadata["image"]["height"])
        assert len(sessions) == 1
        assert (await harness.execute("await host.tool('computer', {action:'reset'});", "call_macos_reset")).result.ok
        assert sessions[0]._process.returncode == 0
        stale = await harness.execute(
            "await host.tool('computer', {action:'validate_observation', window:windowRef, observation:observation.data.observation});",
            "call_macos_stale")
        assert not stale.result.ok and len(sessions) == 2
    assert all(session._process.returncode == 0 for session in sessions)


@pytest.mark.anyio
async def test_macos_replaced_observation_and_failed_refresh_stay_invalid(
    macos_session: DesktopSidecarSession, macos_window: MacWindow, macos_executable: Path,
) -> None:
    session, fixture = macos_session, macos_window
    window = await find_macos_fixture(session, fixture)
    first = await session.observe(window.reference, screenshot=False)
    second = await session.observe(window.reference, screenshot=False)
    with pytest.raises(DesktopError) as replaced:
        await session.validate_observation(window.reference, first.reference)
    assert replaced.value.code == "stale_observation"
    await session.validate_observation(window.reference, second.reference)
    other = await create_desktop_session(macos_executable, platform="darwin")
    try:
        with pytest.raises(DesktopError) as busy:
            await other.list_windows()
        assert busy.value.code == "desktop_busy"
        assert await session.end_activity() is False
        with pytest.raises(DesktopError) as foreign:
            await other.validate_observation(window.reference, second.reference)
        assert foreign.value.code == "stale_observation"
    finally:
        await other.close()
    second = await session.observe(window.reference, screenshot=False)
    await fixture.state("minimize")
    for _ in range(30):
        current = await find_macos_fixture(session, fixture)
        if current.minimized:
            break
        await asyncio.sleep(0.05)
    assert current.minimized
    with pytest.raises(DesktopError) as unavailable:
        await session.observe(current.reference, screenshot=False)
    assert unavailable.value.code == "window_unavailable"
    await fixture.state("restore")
    with pytest.raises(DesktopError) as stale:
        await session.validate_observation(window.reference, second.reference)
    assert stale.value.code == "stale_observation"


@pytest.mark.anyio
async def test_macos_control_and_preview_exclusive_until_owner_exits(
    macos_session: DesktopSidecarSession, macos_window: MacWindow, macos_executable: Path,
) -> None:
    """控制和预览不能叠加指针，持有者异常退出后另一个进程才能显示面板。"""
    owner = macos_session._process
    await find_macos_fixture(macos_session, macos_window)
    initial = await macos_window.wait_for_panels(owner.pid, active=True)
    peer = await create_desktop_session(macos_executable, platform="darwin")
    try:
        with pytest.raises(DesktopError) as busy:
            await peer.list_windows()
        assert busy.value.code == "desktop_busy"
        assert not cursor_candidates(await macos_window.overlays(peer._process.pid))
        preview = await asyncio.create_subprocess_exec(str(macos_executable), "--preview", "1")
        assert await asyncio.wait_for(preview.wait(), 3) == 1
        assert activity_panels(await macos_window.overlays(owner.pid)) == activity_panels(initial)
        owner.kill()
        assert await asyncio.wait_for(owner.wait(), 3) == -signal.SIGKILL
        await macos_window.wait_for_panels(owner.pid, active=False)
        await find_macos_fixture(peer, macos_window)
        await macos_window.wait_for_panels(peer._process.pid, active=True)
    finally:
        await peer.close()


@pytest.mark.anyio
async def test_macos_concurrent_captures_survive_peer_exit(
    macos_session: DesktopSidecarSession, macos_window: MacWindow, macos_executable: Path,
) -> None:
    """两个独立驱动并发采集同一夹具，异常退出只影响自身会话。"""
    peer = await read_only_fixture(macos_executable, macos_window)
    try:
        assert not peer.capabilities.input_supported
        first, second = await asyncio.gather(
            find_macos_fixture(macos_session, macos_window), find_macos_fixture(peer, macos_window),
        )
        with pytest.raises(DesktopError) as protected:
            await peer.observe(second.reference, screenshot=True)
        assert protected.value.code == "capture_denied"
        await macos_window.state("remove_secret")
        for _ in range(8):
            left, right = await asyncio.gather(
                macos_session.observe(first.reference, screenshot=True),
                peer.observe(second.reference, screenshot=True),
            )
            assert left.reference != right.reference
            assert left.bounds == right.bounds
            for frame in (left, right):
                assert frame.image and frame.tree_error is None
                assert any(control.automation_id == "increment" for control in frame.controls)
                with Image.open(io.BytesIO(frame.image.content)) as image:
                    image.load()
                    assert image.size == (frame.image.width, frame.image.height)
        peer._process.kill()
        assert await asyncio.wait_for(peer._process.wait(), 3) == -signal.SIGKILL
        state = await macos_session.observe(first.reference, screenshot=True)
        assert state.image
        await macos_session.validate_observation(first.reference, state.reference)
    finally:
        await peer.close()


@pytest.mark.anyio
async def test_macos_permission_changes_retire_process_and_observations(
    macos_executable: Path, macos_window: MacWindow, tmp_path: Path,
) -> None:
    """轮内连续切换宿主权限，旧进程必须退出，旧观察不能在新权限下生效。"""
    sessions: list[DesktopSidecarSession] = []

    async def factory() -> DesktopSidecarSession:
        session = await create_desktop_session(macos_executable, platform="darwin")
        sessions.append(session)
        return session

    runtime = DesktopRuntime(factory)
    scope = DesktopScope("fixture", str(tmp_path), preset_permissions("read-only"), DesktopActivity())
    try:
        for index in range(6):
            listing = await runtime.execute(scope, ListDesktopWindows())
            assert isinstance(listing, DesktopWindows) and len(sessions) == index + 1
            window = next(item for item in listing.windows if item.pid == macos_window.process.pid)
            state = await runtime.execute(scope, ObserveDesktopWindow(window.reference, screenshot=False))
            assert isinstance(state, DesktopObservation)
            scope = replace(scope, permissions=preset_permissions("auto" if index % 2 == 0 else "read-only"))
            with pytest.raises(DesktopError) as stale:
                await runtime.execute(scope, ValidateDesktopObservation(window.reference, state.reference))
            assert stale.value.code == "stale_observation"
            assert len(sessions) == index + 2 and sessions[-2]._process.returncode == 0
    finally:
        await runtime.close()
    assert all(session._process.returncode == 0 for session in sessions)


@pytest.mark.anyio
async def test_macos_repeated_capture_memory_stays_bounded(
    macos_session: DesktopSidecarSession, macos_window: MacWindow,
) -> None:
    session = macos_session
    window = await find_macos_fixture(session, macos_window)

    async def resident_bytes() -> int:
        """读取真实原生进程的驻留内存，不新增生产诊断入口。"""
        process = await asyncio.create_subprocess_exec("/bin/ps", "-o", "rss=", "-p", str(session._process.pid),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await asyncio.wait_for(process.communicate(), 5)
        assert process.returncode == 0, stderr.decode()
        return int(stdout.strip()) * 1024

    for _ in range(8):
        await session.observe(window.reference, screenshot=True)
    baseline = await resident_bytes()
    samples = []
    for _ in range(4):
        for _ in range(10):
            state = await session.observe(window.reference, screenshot=True)
            assert state.image is not None
            await session.validate_observation(window.reference, state.reference)
        samples.append(await resident_bytes())
    assert max(samples) <= baseline + 64 * 1024**2, (baseline, samples)


@pytest.mark.anyio
async def test_macos_window_capture_excludes_visible_overlay(
    macos_session: DesktopSidecarSession, macos_window: MacWindow, macos_executable: Path, tmp_path: Path,
) -> None:
    session, fixture = macos_session, macos_window
    await fixture.state("large")
    window = await find_macos_fixture(session, fixture)
    await session.activate(window.reference)
    positioning = await session.observe(window.reference, screenshot=True)
    assert positioning.image is not None
    await session.input(DesktopInput(window.reference, positioning.reference, DesktopMove(
        DesktopPoint(round(positioning.image.width * 0.6), round(positioning.image.height * 0.7)), 120)))
    assert await session.end_activity() is False
    await fixture.state("remove_secret")
    reader = await read_only_fixture(macos_executable, fixture)
    try:
        await check_preview_capture(reader, fixture, macos_executable, tmp_path)
    finally:
        await reader.close()


async def check_preview_capture(
    session: DesktopSidecarSession, fixture: MacWindow, macos_executable: Path, tmp_path: Path,
) -> None:
    """预览独占指示层，单窗只读会话在同一位置采样对照图。"""
    window = await find_macos_fixture(session, fixture)
    before = await session.observe(window.reference, screenshot=True)
    assert before.image is not None
    preview = await asyncio.create_subprocess_exec(str(macos_executable), "--preview", "20",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        sample = await fixture.wait_for_panels(preview.pid, active=True)
        panels = activity_panels(sample)
        pointer = cursor_panel(sample)
        screen = next(display for display in sample.displays
                      if display.x <= sample.cursorX < display.x + display.width
                      and display.y <= sample.cursorY < display.y + display.height)
        flipped = screen.x + screen.width - sample.cursorX < 54
        # 等待入场收翼动作结束，再比较静止帧和淡出后的透明通道。
        await asyncio.sleep(0.35)
        initial = await preview_pointer(fixture, preview.pid, pointer, faded=False, flipped=flipped)
        assert await preview_pointer(fixture, preview.pid, pointer, faded=False, flipped=flipped) == initial
        after = await session.observe(window.reference, screenshot=True)
        assert after.image is not None
        assert before.bounds == after.bounds
        later = await fixture.overlays(preview.pid)
        assert activity_panels(later) == panels
        moved = cursor_panel(later)
        primary = sample.displays[0]
        glow = next(item for item in sample.windows if item.visible and item.id != pointer.id
                    and abs(item.x - primary.x) <= 1 and abs(item.y - primary.y) <= 1)
        top_inset = primary.usableTop - primary.y
        first_frame = await asyncio.to_thread(preview_pixels, glow, top_inset)
        await asyncio.sleep(0.75)
        next_frame = await asyncio.to_thread(preview_pixels, glow, top_inset)
        await asyncio.sleep(3.6)
        assert activity_panels(await fixture.overlays(preview.pid)) == panels
        await preview_pointer(fixture, preview.pid, moved, faded=True)
        if sample.reduceMotion:
            assert first_frame == next_frame
        else:
            # 边缘各处的亮暗不同步，较深的光晕也有位移，青蓝峰与靛蓝底之间可辨。
            changes = [a - b for a, b in zip(first_frame.edge, next_frame.edge, strict=True)]
            assert min(changes) <= -5 and max(changes) >= 5
            assert max(abs(a - b) for a, b in zip(first_frame.interior, next_frame.interior, strict=True)) >= 5
            assert max(first_frame.green) - min(first_frame.green) >= 25
        # 预览允许捕获，独立窗口过滤仍须排除与目标重叠的四边泛光和玻璃燕子。
        scale_x, scale_y = before.image.width / before.bounds.width, before.image.height / before.bounds.height
        left = round((min(pointer.x, moved.x) - before.bounds.x - 10) * scale_x)
        top = round((min(pointer.y, moved.y) - before.bounds.y - 10) * scale_y)
        right = round((max(pointer.x + pointer.width, moved.x + moved.width) - before.bounds.x + 10) * scale_x)
        bottom = round((max(pointer.y + pointer.height, moved.y + moved.height) - before.bounds.y + 10) * scale_y)
        assert 0 <= left < right <= before.image.width and 0 <= top < bottom <= before.image.height
        with Image.open(io.BytesIO(before.image.content)) as first, Image.open(io.BytesIO(after.image.content)) as second:
            first.save(tmp_path / "before.png")
            second.save(tmp_path / "during.png")
            difference = ImageChops.difference(first.convert("RGB"), second.convert("RGB")).crop((left, top, right, bottom))
            # SCK 转为 sRGB 时可能产生个位数舍入差，玻璃燕子的差异远高于此阈值。
            assert all(maximum <= 3 for _, maximum in difference.getextrema()), difference.getextrema()
        assert await session.end_activity() is False
        await fixture.state("escape")
        assert await asyncio.wait_for(preview.wait(), 3) == 0
    finally:
        if preview.returncode is None:
            preview.terminate()
        await asyncio.wait_for(preview.communicate(), 5)
