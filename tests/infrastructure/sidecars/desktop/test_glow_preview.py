import asyncio
import io
import json
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from infrastructure.sidecars.desktop.protocol import _image
from infrastructure.sidecars.desktop.session import create_desktop_session


def check_primary_light(image: Image.Image, scale: float, top_inset: float = 0) -> None:
    """在主屏的泛光层内检查星点、双弧和两侧留白，坐标以逻辑点计。"""
    cx, cy = image.width / 2, (top_inset + 24) * scale

    def patch(left: int, top: int, right: int, bottom: int) -> Image.Image:
        return image.crop((round(cx + left * scale), round(cy + top * scale),
                           round(cx + right * scale), round(cy + bottom * scale))).convert("RGBA")

    star = patch(-2, -2, 2, 2)
    assert max(min(pixel) for pixel in star.get_flattened_data()) > 185
    for side in (-1, 1):
        arc = patch(20 * side - 4, -6, 20 * side + 4, -2)
        assert any(blue > 200 and alpha > 120 for _, _, blue, alpha in arc.get_flattened_data())
        # 旧版窄条延伸到 ±64，宽条还覆盖更远的区域。两侧允许有流动的泛光。
        for distance in (58, 70, 110):
            pixel = image.getpixel((round(cx + side * distance * scale), round(cy + 3 * scale)))
            assert max(abs(a - b) for a, b in zip(pixel[:3], (18, 33, 56), strict=True)) > 5


@pytest.mark.parametrize(("scale", "inset", "mode"), [(1, 0, "RGB"), (1.5, 0, "RGBA"), (2, 32, "RGBA")])
def test_primary_light_requires_both_arcs_and_star_without_backplate(scale: float, inset: int, mode: str) -> None:
    image = Image.new(mode, (round(320 * scale), round(100 * scale)), (10, 48, 106, 130))
    cx, cy = round(image.width / 2), round((inset + 24) * scale)
    image.putpixel((cx, cy), (245, 252, 255))
    for side in (-1, 1):
        image.putpixel((cx + round(side * 20 * scale), cy - round(4 * scale)), (151, 218, 242))
    check_primary_light(image, scale, inset)
    for x, y in ((0, 0), (-20, -4), (20, -4), (-58, 3), (70, 3), (-110, 3)):
        bad = image.copy()
        bad.putpixel((round(cx + x * scale), round(cy + y * scale)), (18, 33, 56))
        with pytest.raises(AssertionError):
            check_primary_light(bad, scale, inset)


def check_motion(first: Image.Image, second: Image.Image, scale: float, motion: bool) -> None:
    assert first.size == second.size
    w, h = first.size
    inset = round(5 * scale)
    deltas = []
    # PNG 可保留原生窗口的透明度，或已合成在黑底上。统一取实际可见的颜色分量。
    def pixels(image: Image.Image) -> Image.Image:
        result = Image.new("RGB", image.size)
        result.paste(image, (0, 0), image.getchannel("A") if "A" in image.getbands() else None)
        return result

    first, second = pixels(first), pixels(second)
    for x, y, dx, dy in ((0, inset, w, 0), (w - 1 - inset, 0, 0, h),
                         (0, h - 1 - inset, w, 0), (inset, 0, 0, h)):
        positions = [(x + dx * i // 32, y + dy * i // 32) for i in range(1, 32)]
        before = [first.getpixel(point)[2] for point in positions]
        after = [second.getpixel(point)[2] for point in positions]
        for values in (before, after):
            assert max(values) >= 100 and max(values) - min(values) >= 40
        changes = [b - a for a, b in zip(before, after, strict=True)]
        changes.extend(second.getpixel(p)[1] - first.getpixel(p)[1] for p in positions)
        if motion:
            assert max(map(abs, changes)) > 4
        else:
            assert not any(changes)
        deltas.extend(changes)
    if motion:
        # 在同一帧间隔内应有亮度上升和下降的不同区域，排除全屏同相闪烁。
        assert min(deltas) < -8 and max(deltas) > 8
    # 距外沿约十分之一短边处仍应有可见、会流动的蓝光。
    inner = round(min(0.10 * min(w, h), 86 * scale))
    inside = [(w * i // 32, h - 1 - inner) for i in range(3, 30)]
    inside.extend((inner, h * i // 32) for i in range(3, 30))
    inside.extend((w - 1 - inner, h * i // 32) for i in range(3, 30))
    for image in (first, second):
        assert max(image.getpixel(point)[2] for point in inside) >= 26
        assert image.getpixel((w // 2, h // 2))[2] < 5
    if motion:
        assert max(abs(first.getpixel(p)[2] - second.getpixel(p)[2]) for p in inside) > 6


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
            assert abs(pointer.bounds.width / pointer.display_scale - 96) <= 1
            assert abs(pointer.bounds.height / pointer.display_scale - 96) <= 1
        await asyncio.sleep(0.3)
        second = await observer.list_windows()
        by_reference = {window.reference: window for window in second.windows}
        assert all(by_reference[window.reference].bounds == window.bounds for window in glows)
        # 环境光逐帧变化，正式 observe 会按设计拒绝在观察过程中发生变化的窗口。
        fixture = repository_root / "tests/fixtures/cua_encoding/bin/Release/net10.0-windows10.0.19041.0/Encoding.exe"
        sampled = await asyncio.to_thread(
            subprocess.run, [str(fixture), "--sample-glow", str(process.pid)],
            capture_output=True, check=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        frames = json.loads(sampled.stdout)
        later = {window.reference: window for window in (await observer.list_windows()).windows}
        for window in pointers:
            moved = any(state[window.reference].bounds != window.bounds for state in (by_reference, later))
            assert moved is frames["motion"]
        initial, later = _image(frames["first"]), _image(frames["second"])
        with Image.open(io.BytesIO(initial.content)) as image, Image.open(io.BytesIO(later.content)) as following:
            scale = image.width / frames["logicalWidth"]
            check_motion(image, following, scale, frames["motion"])
            check_primary_light(image, scale)
            check_primary_light(following, scale)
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
