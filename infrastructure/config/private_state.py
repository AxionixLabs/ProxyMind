# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import os
import stat
import tempfile
from pathlib import Path

from metadata import const


def check_private_state(path: Path, *, directory: bool = False) -> None:
    """限制凭据只保存在用户私有目录，拒绝链接和非普通文件。"""
    info = path.lstat()
    if not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode):
        raise PermissionError("Private storage must not use symbolic links.")
    if os.name == "nt":
        if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError("Private storage must not use links or junctions.")
    elif info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Private storage must be private to the current user.")


def write_private_state(path: Path, data: str) -> None:
    """同目录私有文件关闭后再原子替换，兼容 Windows 的文件共享限制。"""
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(data.encode(const.CHARSET))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


if __name__ == '__main__':
    pass
