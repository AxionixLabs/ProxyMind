# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import sys
from pathlib import Path

from sidecars.helix.utilities import const

APP_ENTRY_NAMES = {const.APP_NAME, f"{const.APP_NAME}.exe"}


def app_root() -> Path:
    """推断当前应用入口所在根目录。"""
    software = Path(sys.argv[0]).name.strip().lower()

    if software in APP_ENTRY_NAMES:
        return Path(sys.argv[0]).resolve().parent

    return Path(__file__).resolve().parents[1]


def resource_path(*parts: str) -> Path:
    """源码和原生分发均从服务根目录查找资源。"""
    return app_root().joinpath(*parts)


if __name__ == "__main__":
    pass
