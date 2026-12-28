# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import shutil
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
            "--macos-app-icon=schematic/resources/images/macos/helix_macos_icn.png",
        ]
    elif platform == "win32":
        target = "windows"
        options = [
            "--mode=standalone",
            f"--product-name={const.APP_DESC}",
            f"--product-version={const.APP_VERSION}",
            "--windows-icon-from-ico=schematic/resources/icons/helix_windows_icn.ico",
            "--show-memory",
            "--assume-yes-for-downloads",
        ]
    else:
        raise ValueError(f"Unsupported build platform: {platform}")

    return [
        sys.executable, "-m", "nuitka",
        *options,
        "--include-data-dir=backend/web=web",
        f"--include-raw-dir=backend/requires/{target}=requires/{target}",
        "--show-progress",
        f"--output-dir=schematic/supports/{target}",
        f"backend/{const.APP_NAME}.py",
    ]


def main() -> None:
    """在项目根目录构建独立服务，成功后仅清理该服务的中间目录。"""
    root = Path(__file__).resolve().parents[1]
    subprocess.run(build_command(sys.platform), cwd=root, check=True)
    macos = sys.platform == "darwin"
    output = root / "schematic" / "supports" / ("macos" if macos else "windows")
    intermediate_suffixes = (".build", ".dist") if macos else (".build",)
    for suffix in intermediate_suffixes:
        directory = output / f"{const.APP_NAME}{suffix}"
        if directory.is_dir():
            shutil.rmtree(directory)


if __name__ == "__main__":
    main()
