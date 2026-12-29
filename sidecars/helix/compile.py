# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import subprocess
import sys
from pathlib import Path

from sidecars.helix.utilities import const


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
        ]
    else:
        raise ValueError(f"Unsupported build platform: {platform}")

    return [
        sys.executable, "-m", "nuitka",
        "--assume-yes-for-downloads",
        *options,
        f"--output-filename={const.APP_NAME}",
        f"--output-folder-name={const.APP_NAME}",
        "--remove-output",
        "--include-data-dir=sidecars/helix/web=web",
        f"--include-raw-dir=sidecars/helix/requires/{target}=requires/{target}",
        "--show-progress",
        f"--output-dir={output}",
        "sidecars/helix/service.py",
    ]


def main() -> None:
    """将原生构建入口交给统一发布流程。"""
    root = Path(__file__).resolve().parents[2]
    subprocess.run([sys.executable, "build.py", const.APP_NAME, *sys.argv[1:]], cwd=root, check=True)


if __name__ == "__main__":
    main()
