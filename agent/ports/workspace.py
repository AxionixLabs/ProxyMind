# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import dataclass
from pathlib import Path

__all__ = (
    "FileSearchMatch",
    "FileSearchPort",
    "FileSearchQuery",
    "FileSearchUpdate",
    "WorkspaceChangePort",
)


@dataclass(frozen=True, slots=True)
class FileSearchMatch:
    """保存工作区相对路径，命中位置按正斜杠路径的 Python 字符下标计。"""

    relative: str
    is_directory: bool
    indices: tuple[int, ...] = ()


FileSearchQuery: typing.TypeAlias = typing.Callable[[str], typing.Awaitable[None]]
FileSearchUpdate: typing.TypeAlias = typing.Callable[[str, tuple[FileSearchMatch, ...]], None]


class FileSearchPort(typing.Protocol):
    """由内核适配器提供按工作区隔离的搜索，调用方退出上下文时释放连接。"""

    def open(self, root: Path, publish: FileSearchUpdate) -> typing.AsyncContextManager[FileSearchQuery]:
        """提交词变更无需等待索引完成。菜单存续期间按原词发布零到多次完整快照。"""
        ...


class WorkspaceChangePort(typing.Protocol):
    """由 Harness 持有一次工作区切换，根会话结束后同步提交。"""

    def commit(self) -> None:
        """提交已准备的依赖，不执行配置解析或外部 I/O。"""
        ...


if __name__ == '__main__':
    pass
