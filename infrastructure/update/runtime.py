# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import stat
import typing
import zipfile
from pathlib import (
    Path,
    PurePosixPath,
    PureWindowsPath,
)

from infrastructure.errors import AppError
from protocol.schema.json_value import JsonValue


class UpgradeProgress(typing.Protocol):
    """前端在运行库准备期间展示进度，结束或取消后停止展示。"""

    async def start(self, state: dict[str, JsonValue]) -> None:
        """启动升级进度展示。"""
        ...

    async def stop(self) -> None:
        """停止升级进度展示。"""
        ...


class Upgrade:
    """在本地发布检查中验证归档，实际安装由受信程序负责。"""

    @staticmethod
    def safe_extract_zip(
        archive_path: Path, extract_dir: Path, *, max_bytes: int = 2 * 1024**3, max_files: int = 20000,
    ) -> None:
        """校验 zip 成员路径后解压到指定目录。"""
        extract_root = extract_dir.resolve()

        with zipfile.ZipFile(archive_path, "r") as zf:
            members = zf.infolist()
            if len(members) > max_files or sum(info.file_size for info in members) > max_bytes:
                raise AppError("Install failed: archive exceeds extraction limits")
            seen: set[str] = set()
            for info in members:
                raw_name = info.filename
                member = PurePosixPath(raw_name)
                windows = PureWindowsPath(raw_name)
                parts = raw_name.rstrip("/").split("/")
                mode = stat.S_IFMT(info.external_attr >> 16)
                if (member.is_absolute() or windows.drive or "\\" in raw_name
                        or any(part in {"", ".", ".."} or part.endswith((".", " "))
                               or ":" in part or PureWindowsPath(part).is_reserved() for part in parts)
                        or mode not in {0, stat.S_IFREG, stat.S_IFDIR}):
                    raise AppError(f"Install failed: unsafe archive path: {raw_name}")
                key = member.as_posix().casefold()
                if key in seen:
                    raise AppError("Install failed: duplicate archive member")
                seen.add(key)
                target = (extract_root / member).resolve()
                if target == extract_root:
                    continue
                if not target.is_relative_to(extract_root):
                    raise AppError(f"Install failed: unsafe archive path: {raw_name}")

            zf.extractall(extract_root)


if __name__ == '__main__':
    pass
