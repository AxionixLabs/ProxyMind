# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import contextlib
import os
import typing
from pathlib import Path

from sidecars.helix.utilities import const

SERVICE_HOME_ENV = f"{const.APP_NAME.upper()}_HOME"

DATA_STORAGE_DIR = r"storage"
DATA_OUTPUT_DIR = r"outputs"
STORAGE_ENV_NAME = f"{const.APP_NAME.upper()}_STORAGE_ROOT"


def tool_service_home(
    *,
    environment: typing.Mapping[str, str] | None = None,
    user_home: Path | None = None,
) -> Path:
    """解析服务独立的数据目录，仅接受服务专用的路径配置。"""
    source = os.environ if environment is None else environment
    if root := source.get(STORAGE_ENV_NAME) or source.get(SERVICE_HOME_ENV):
        return Path(root).expanduser()
    return (Path.home() if user_home is None else user_home) / f".{const.APP_NAME}"


def ensure_writable_dir(path: Path) -> Path:
    """确保目录存在且可写，并返回目录路径。"""
    target = Path(path).expanduser()
    target.mkdir(parents=True, exist_ok=True)

    probe = target / f".write_probe_{os.getpid()}_{id(target)}"
    with probe.open("w", encoding=const.CHARSET) as file:
        file.write("")
    with contextlib.suppress(OSError):
        probe.unlink()

    return target


def ensure_writable_file(path: Path) -> Path:
    """确保文件所在目录和文件本身可写，并返回文件路径。"""
    target = Path(path).expanduser()
    ensure_writable_dir(target.parent)

    with target.open("a+b"):
        pass

    return target


def data_root() -> Path:
    """返回可写应用数据根目录；不可写时直接抛错。"""
    return ensure_writable_dir(tool_service_home())


def storage_dir() -> Path:
    """返回可写 storage 目录。"""
    return ensure_writable_dir(data_root() / DATA_STORAGE_DIR)


def output_base_dir(output_dir: str | None = None) -> Path:
    """返回可写输出根目录；不可写时直接抛错。"""
    if output_dir:
        return ensure_writable_dir(Path(output_dir).expanduser().resolve())
    return ensure_writable_dir(storage_dir() / DATA_OUTPUT_DIR)


if __name__ == "__main__":
    pass
