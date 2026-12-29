import os
import stat
from pathlib import Path

import pytest


def track_entry_permissions(monkeypatch: pytest.MonkeyPatch, entry_name: str) -> None:
    """Windows 不保存 Unix 执行位，按文件身份记录指定入口的权限变化。"""
    if os.name != "nt":
        return

    modes: dict[tuple[int, int], int] = {}
    original_chmod = Path.chmod
    original_stat = Path.stat

    def chmod(path: Path, mode: int, *, follow_symlinks: bool = True) -> None:
        """保留真实 chmod 的错误，并记录 Windows 无法还原的权限位。"""
        original_chmod(path, mode, follow_symlinks=follow_symlinks)
        if path.name == entry_name:
            info = original_stat(path, follow_symlinks=follow_symlinks)
            modes[info.st_dev, info.st_ino] = stat.S_IMODE(mode)

    def read_stat(path: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        """仅为写过权限的入口补入记录的模式。"""
        info = original_stat(path, follow_symlinks=follow_symlinks)
        mode = modes.get((info.st_dev, info.st_ino))
        if mode is None:
            return info
        return os.stat_result((stat.S_IFMT(info.st_mode) | mode, *info[1:]))

    monkeypatch.setattr(Path, "chmod", chmod)
    monkeypatch.setattr(Path, "stat", read_stat)
