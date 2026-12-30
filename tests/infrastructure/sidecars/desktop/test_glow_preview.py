import asyncio
import io
import json
import subprocess
from pathlib import Path

import pytest
from PIL import (
    Image,
    ImageDraw,
)

from agent.ports.desktop import DesktopError
from infrastructure.sidecars.desktop.protocol import _image
from infrastructure.sidecars.desktop.session import create_desktop_session
from tests.infrastructure.sidecars.desktop.test_native_reliability import (
    ControlledWindow,
    controlled_window,
)


def check_primary_light(image: Image.Image, scale: float, top_inset: float = 0) -> None:
    """在主屏的泛光层内检查亮点、掠翼和两侧留白，坐标以逻辑点计。"""
    cx, cy = image.width / 2, (top_inset + 24) * scale

    def patch(left: int, top: int, right: int, bottom: int) -> Image.Image:
        return image.crop((round(cx + left * scale), round(cy + top * scale),
                           round(cx + right * scale), round(cy + bottom * scale))).convert("RGBA")

    # 直径 8 点的亮核应覆盖约 50 平方点。抗锯齿外沿比中心暗，分别校验亮度和轮廓。
    assert max(min(pixel) for pixel in patch(-2, -2, 2, 2).get_flattened_data()) > 185
    dot = patch(-6, -6, 6, 6)
    bright = bytes(min(pixel) > 160 for pixel in dot.get_flattened_data())
    bounds = Image.frombytes("L", dot.size, bright).getbbox()
    assert bounds is not None
    assert 6.5 <= (bounds[2] - bounds[0]) / scale <= 9.5
    assert 6.5 <= (bounds[3] - bounds[1]) / scale <= 9.5
    assert 36 <= sum(bright) / (scale * scale) <= 62
    for side in (-1, 1):
        # 分别检查主弧近端、上扬的翼尖和主弧下方的短弧。
        for distance, top, bottom in ((26, -4, 3), (56, -16, -9), (20, 5, 9)):
            arc = patch(distance * side - 6, top, distance * side + 6, bottom)
            lit = sum(blue > 200 and alpha > 120 for _, _, blue, alpha in arc.get_flattened_data())
            assert lit >= 6 * scale * scale
        # 在弧光下方检查旧窄条的填充色，在 160 点画布两侧检查旧宽条。
        for distance, offset in ((52, 12), (85, 3), (110, 3)):
            pixel = image.getpixel((round(cx + side * distance * scale), round(cy + offset * scale)))
            assert max(abs(a - b) for a, b in zip(pixel[:3], (18, 33, 56), strict=True)) > 5


@pytest.mark.parametrize(("scale", "inset", "mode"), [(1, 0, "RGB"), (1.5, 0, "RGBA"), (2, 32, "RGBA")])
def test_primary_light_requires_both_arcs_and_star_without_backplate(scale: float, inset: int, mode: str) -> None:
    background = (10, 48, 106, 130)
    image = Image.new(mode, (round(320 * scale), round(100 * scale)), background)
    cx, cy = round(image.width / 2), round((inset + 24) * scale)
    draw = ImageDraw.Draw(image)
    for side in (-1, 1):
        for path in (((10, 5), (25, 0), (56, -13), (73, -11)), ((12, 8), (24, 5), (38, 0))):
            draw.line([(cx + round(side * x * scale), cy + round(y * scale)) for x, y in path],
                      fill=(151, 218, 242), width=round(2 * scale))
    radius = round(2 * scale)
    draw.ellipse((cx - radius, cy - radius, cx + radius - 1, cy + radius - 1), fill=(245, 252, 255))
    with pytest.raises(AssertionError):
        check_primary_light(image, scale, inset)
    radius = round(4 * scale)
    draw.ellipse((cx - radius, cy - radius, cx + radius - 1, cy + radius - 1), fill=(245, 252, 255))
    check_primary_light(image, scale, inset)
    for side in (-1, 1):
        for distance, top, bottom in ((60, -20, 0), (20, 5, 9)):
            bad = image.copy()
            x = cx + side * distance * scale
            bad.paste(background, (round(x - 12 * scale), round(cy + top * scale),
                                   round(x + 12 * scale), round(cy + bottom * scale)))
            with pytest.raises(AssertionError):
                check_primary_light(bad, scale, inset)
    for x, y in ((-52, 12), (85, 3), (-110, 3)):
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
async def test_glow_preview_shows_without_activation_and_closes(
    native_executable: Path, repository_root: Path, controlled_window: ControlledWindow,
) -> None:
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
        with pytest.raises(DesktopError) as busy:
            await observer.list_windows()
        assert busy.value.code == "desktop_busy"
        # 预览独占控制权，使用独立夹具按进程和窗口句柄读取几何。
        query = f"overlays {process.pid}"
        first = json.loads(await controlled_window.exchange(query))["overlays"]
        glows = [item for item in first if item["title"] == "Desktop visual preview"]
        pointers = [item for item in first if item["title"] == "Desktop pointer preview"]
        assert len(glows) == len(pointers) == started["monitors"]
        for pointer in pointers:
            assert abs(pointer["width"] * 96 / pointer["dpi"] - 96) <= 1
            assert abs(pointer["height"] * 96 / pointer["dpi"] - 96) <= 1
        await asyncio.sleep(0.3)
        second = json.loads(await controlled_window.exchange(query))["overlays"]
        assert all(glow in second for glow in glows)
        # 环境光逐帧变化，正式 observe 会按设计拒绝在观察过程中发生变化的窗口。
        fixture = repository_root / "tests/fixtures/cua_encoding/bin/Release/net10.0-windows10.0.19041.0/Encoding.exe"
        sampled = await asyncio.to_thread(
            subprocess.run, [str(fixture), "--sample-glow", str(process.pid)],
            capture_output=True, check=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        frames = json.loads(sampled.stdout)
        later = json.loads(await controlled_window.exchange(query))["overlays"]
        for window in pointers:
            positions = {(window["x"], window["y"])}
            for sample in (second, later):
                current, = [item for item in sample if item["handle"] == window["handle"]]
                positions.add((current["x"], current["y"]))
            moved = len(positions) > 1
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
