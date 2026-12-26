import asyncio
import io
import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from infrastructure.sidecars.desktop.protocol import _image
from infrastructure.sidecars.desktop.session import create_desktop_session


def check_motion(first: Image.Image, second: Image.Image, scale: float, motion: bool) -> None:
    assert first.size == second.size
    w, h = first.size
    inset = round(10 * scale)
    deltas = []
    for x, y, dx, dy in ((0, inset, w, 0), (w - 1 - inset, 0, 0, h),
                         (0, h - 1 - inset, w, 0), (inset, 0, 0, h)):
        positions = [(x + dx * i // 32, y + dy * i // 32) for i in range(1, 32)]
        before = [first.getpixel(point)[2] for point in positions]
        after = [second.getpixel(point)[2] for point in positions]
        assert min(before + after) > 12
        changes = [b - a for a, b in zip(before, after, strict=True)]
        if motion:
            assert max(map(abs, changes)) > 4
        else:
            assert not any(changes)
        deltas.extend(changes)
    if motion:
        # 在同一帧间隔内应有亮度上升和下降的不同区域，排除全屏同相闪烁。
        assert min(deltas) < -8 and max(deltas) > 8
    # 距外沿约十分之一短边处仍应有可见、会流动的蓝光。
    inner = round(min(0.10 * min(w, h), 120 * scale))
    inside = [(w * i // 32, h - 1 - inner) for i in range(3, 30)]
    inside.extend((inner, h * i // 32) for i in range(3, 30))
    inside.extend((w - 1 - inner, h * i // 32) for i in range(3, 30))
    for image in (first, second):
        assert max(image.getpixel(point)[2] for point in inside) >= 26
        assert image.getpixel((w // 2, h // 2))[2] < 5
    if motion:
        assert max(abs(first.getpixel(p)[2] - second.getpixel(p)[2]) for p in inside) > 6
    label = (round(w / 2 - 48 * scale), round(26 * scale), round(w / 2 + 48 * scale), round(44 * scale))
    assert first.crop(label).tobytes() == second.crop(label).tobytes()


@pytest.mark.anyio
async def test_glow_preview_shows_without_activation_and_closes(native_executable: Path, repository_root: Path) -> None:
    process = await asyncio.create_subprocess_exec(
        str(native_executable), "--preview-glow", "6",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    observer = None
    try:
        assert process.stdout is not None
        started = json.loads(await asyncio.wait_for(process.stdout.readline(), 10))
        assert started["event"] == "glow_started"
        assert started["pointerWindows"] == started["monitors"] >= 1
        assert started["visibleWindows"] == started["monitors"] * 2
        assert started["foregroundUnchanged"] is True
        assert started["clickThrough"] is True
        observer = await create_desktop_session(native_executable)
        first = await observer.list_windows()
        glows = [window for window in first.windows if window.pid == process.pid and window.title == "Desktop visual preview"]
        pointers = [window for window in first.windows if window.pid == process.pid and window.title == "Desktop pointer preview"]
        assert len(glows) == len(pointers) == started["monitors"]
        for pointer in pointers:
            assert 53 <= pointer.bounds.width / pointer.display_scale <= 67
            assert 53 <= pointer.bounds.height / pointer.display_scale <= 67
        await asyncio.sleep(0.3)
        second = await observer.list_windows()
        by_reference = {window.reference: window for window in second.windows}
        assert all(by_reference[window.reference].bounds == window.bounds for window in glows)
        assert all(by_reference[window.reference].bounds != window.bounds for window in pointers)
        # 环境光逐帧变化，正式 observe 会按设计拒绝在观察过程中发生变化的窗口。
        fixture = repository_root / "tests/fixtures/cua_encoding/bin/Release/net10.0-windows10.0.19041.0/Encoding.exe"
        sampled = await asyncio.to_thread(
            subprocess.run, [str(fixture), "--sample-glow", str(process.pid)],
            capture_output=True, check=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        frames = json.loads(sampled.stdout)
        initial, later = _image(frames["first"]), _image(frames["second"])
        with Image.open(io.BytesIO(initial.content)) as image, Image.open(io.BytesIO(later.content)) as following:
            scale = image.width / frames["logicalWidth"]
            check_motion(image, following, scale, frames["motion"])
            center = image.width / 2
            # 在同一列上下取样，蓝色 Esc 分区应沿弧线向左收拢，右下露出白底。
            seam = round(center - 20 * scale)
            upper = image.getpixel((seam, round(25 * scale)))
            lower = image.getpixel((seam, round(47 * scale)))
            assert upper[2] - upper[0] > 18 and lower[0] > 235 and lower[2] - lower[0] < 15
            for left, right in ((-52, -26), (-6, 48)):
                area = image.crop((round(center + left * scale), round(25 * scale),
                                   round(center + right * scale), round(45 * scale)))
                darkest, brightest = area.convert("L").getextrema()
                assert darkest < 150 and brightest > 160 and brightest - darkest > 80
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        assert process.returncode == 0 and not stderr
        stopped = json.loads(stdout)
        assert stopped["event"] == "glow_stopped"
        assert stopped["reason"] == "timeout"
        assert stopped["visibleWindows"] == 0
        timing = stopped["frameTiming"]
        assert timing["samples"] > 0
        assert 0 < timing["meanMs"] <= timing["maximumMs"]
        assert 0 < timing["p95Ms"] <= timing["maximumMs"]
        assert timing["p95Ms"] <= timing["p99Ms"] <= timing["maximumMs"]
        assert 0 <= timing["over34Ms"] <= timing["samples"]
    finally:
        try:
            if observer is not None:
                await observer.close()
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()


@pytest.mark.anyio
@pytest.mark.parametrize("duration", ["0", "121", "invalid"])
async def test_glow_preview_rejects_invalid_duration(native_executable: Path, duration: str) -> None:
    process = await asyncio.create_subprocess_exec(
        str(native_executable), "--preview-glow", duration,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        assert process.returncode == 2
        assert not stdout
        assert b"Expected --preview-glow" in stderr
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
