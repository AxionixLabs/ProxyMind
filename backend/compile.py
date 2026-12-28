# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import subprocess
import sys
from pathlib import Path

from backend.utilities import const


def build_command(platform: str) -> list[str]:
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
        f"--output-dir=schematic/supports/{target}",
        "backend/service.py",
    ]


def main() -> None:
    """构建独立服务，清理编译器在应用包旁留下的空目录。"""
    root = Path(__file__).resolve().parents[1]
    subprocess.run(build_command(sys.platform), cwd=root, check=True)
    if sys.platform == "darwin":
        staging = root / "schematic" / "supports" / "macos" / f"{const.APP_NAME}.dist"
        if staging.is_dir() and not any(staging.iterdir()):
            staging.rmdir()


if __name__ == "__main__":
    main()
