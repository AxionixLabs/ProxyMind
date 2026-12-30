# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""在 Windows x64 构建独立 Swift 验收目录，不接入客户端安装或发布流程。"""

import asyncio
import platform
import sys
import tempfile
from pathlib import Path

from infrastructure.errors import AppError
from infrastructure.sidecars.desktop.session import create_desktop_session
from tools import sky_source
from tools.runtime_export import run


async def verify(executable: Path) -> None:
    """通过宿主的私有协议核对启动、能力与活动关闭，不枚举窗口或发送输入。"""
    session = await create_desktop_session(executable, platform="win32")
    try:
        capabilities = session.capabilities
        if (capabilities.coordinate_space != "physical_screen_pixels" or not capabilities.capture_supported
                or not capabilities.input_supported):
            raise AppError("Incomplete Windows desktop capabilities")
        if await session.end_activity():
            raise AppError("Unexpected interruption before the first desktop activity")
    finally:
        await session.close()


def build(output: Path) -> Path:
    """在全新目录运行 Sky 的测试与构建，宿主复验成功后才保留候选文件。"""
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".swift-", dir=output.parent) as temporary:
        stage = Path(temporary)
        package = sky_source.checkout(stage) / "drivers/computer"
        runtime = stage / "candidate"
        runtime.mkdir()
        run(package, sys.executable, "-I", "build_windows.py", "--output", str(runtime))
        executable = runtime / "desktop-sidecar.exe"
        for path in (executable, runtime / "swiftCore.dll", runtime / "LICENSE.md"):
            if not path.is_file() or not path.stat().st_size:
                raise AppError(f"Missing Windows Swift file: {path.name}")
        for path in runtime.iterdir():
            if path.is_symlink() or not path.is_file() or path.resolve().parent != runtime.resolve():
                raise AppError(f"Invalid Windows Swift file: {path.name}")
        asyncio.run(verify(executable))
        runtime.rename(output)
    return output / executable.name


if __name__ == "__main__":
    if sys.platform != "win32" or platform.machine().lower() not in {"amd64", "x86_64"}:
        sys.exit("Windows x64 is required to build the Swift desktop candidate")
    root = Path(__file__).resolve().parents[1]
    print(build(root / "artifacts/candidates/sky-windows" / sky_source.SKY_REVISION))
