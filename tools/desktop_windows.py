# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""构建正式 Windows x64 桌面组件，在打包前用 Sky 协议复验。"""

import shutil
import sys
import tempfile
from pathlib import Path

from infrastructure.errors import AppError
from infrastructure.sidecars.assets import (
    WINDOWS_DESKTOP_EXECUTABLE,
    desktop_runtime_files,
)
from tools import sky_source
from tools.runtime_export import run


def build(runtime: Path) -> None:
    """调用 Sky 的原生构建、测试与依赖收集入口，复验目录后交给统一签发流程。"""
    with tempfile.TemporaryDirectory(prefix="cua-windows-") as temporary:
        stage = Path(temporary)
        notices = stage / "notices"
        package = sky_source.prepare_driver(stage, notices)
        run(package, sys.executable, "-I", "build_windows.py", "--output", str(runtime))
        if (runtime / "LICENSE.md").read_bytes() != (notices / "LICENSE.md").read_bytes():
            raise AppError("Sky desktop license mismatch")
        for name in ("SOURCE.txt", "SkyComputer-source.zip"):
            with (runtime / name).open("xb") as output:
                with (notices / name).open("rb") as source:
                    shutil.copyfileobj(source, output)
        desktop_runtime_files(runtime, platform="win32")
        sky_source.verify_driver(package, runtime / WINDOWS_DESKTOP_EXECUTABLE)


if __name__ == '__main__':
    pass
