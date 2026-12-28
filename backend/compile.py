# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import subprocess
import sys
from pathlib import Path

from backend.utilities import const


def build_command(platform: str, output: Path) -> list[str]:
    """生成当前平台的编译命令，分离包显示名与稳定的程序标识。"""
    if platform == "darwin":
        target = "macos"
        options = [
            "--macos-create-app-bundle",
            f"--macos-app-name={const.APP_DESC}",
            f"--macos-signed-app-name={const.MACOS_BUNDLE_ID}",
            f"--macos-app-version={const.APP_VERSION}",
            "--macos-app-icon=schematic/resources/images/macos/service_macos_icn.png",
        ]
    elif platform == "win32":
        target = "windows"
        options = [
            "--mode=standalone",
            f"--product-name={const.APP_DESC}",
            f"--product-version={const.APP_VERSION}",
            "--windows-icon-from-ico=schematic/resources/icons/service_windows_icn.ico",
            "--show-memory",
            "--assume-yes-for-downloads",
        ]
    else:
        raise ValueError(f"Unsupported build platform: {platform}")

    return [
        sys.executable, "-m", "nuitka",
        *options,
        f"--output-filename={const.APP_NAME}",
        f"--output-folder-name={const.APP_NAME}",
        "--remove-output",
        "--include-data-dir=backend/web=web",
        f"--include-raw-dir=backend/requires/{target}=requires/{target}",
        "--show-progress",
        f"--output-dir={output}",
        "backend/service.py",
    ]


def main() -> None:
    """将原生构建入口交给统一发布流程。"""
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, "build.py", const.APP_NAME, *sys.argv[1:]], cwd=root, check=True)


if __name__ == "__main__":
    main()
