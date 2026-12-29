# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import os
import typing
from pathlib import Path

from prompt_toolkit.completion import Completion

from agent.ports.workspace import (
    FileSearchMatch,
    FileSearchPort,
)
from observability import observe_exception
from .skills import skill_query_token

FILE_SEARCH_RESULT_LIMIT = 20


class FileSearchManager:
    """在 TUI 事件循环上管理一次 `@` 菜单的查询和结果。"""

    def __init__(self) -> None:
        self._backend: FileSearchPort | None = None
        self._root: Path | None = None
        self._query = ""
        self._matches: tuple[FileSearchMatch, ...] = ()
        self._waiting = False
        self._changed = asyncio.Event()
        self._session: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._connected = False
        self._refresh: typing.Callable[[], None] = lambda: None

    def bind(self, backend: FileSearchPort) -> None:
        """绑定宿主提供的工作区搜索能力，首次查询才打开连接。"""
        self.cancel()
        self._backend = backend

    def bind_refresh(self, refresh: typing.Callable[[], None]) -> None:
        """绑定候选到达时的菜单刷新动作。"""
        self._refresh = refresh

    def completions(
        self,
        text: str,
        *,
        workspace_root: Path | str | None,
    ) -> tuple[Completion, ...]:
        """提交当前非空查询并只读取相同输入的候选。"""
        token = skill_query_token(text)
        if not token or not token.startswith("@") or len(token) == 1:
            self.cancel()
            return ()
        if self._backend is None or workspace_root is None:
            self.cancel()
            return ()

        root = Path(workspace_root)
        if root != self._root:
            self.cancel()
            self._root = root
        query = _normalize_query(token[1:])
        if query != self._query:
            self._query = query
            self._waiting = True
            self._changed.set()
            if self._session is None:
                self._start(self._backend, root)
        if self._waiting:
            return ()
        return tuple(_completion(token, match) for match in self._matches)

    def pending_preview(self, token: str) -> tuple[Completion, ...]:
        """新查询等待期间只供渲染上一页，旧路径不能进入编辑器的可选候选。"""
        if not self._waiting or not token.startswith("@") or _normalize_query(token[1:]) != self._query:
            return ()
        return tuple(_completion(token, match) for match in self._matches)

    def _start(self, backend: FileSearchPort, root: Path) -> None:
        """跟踪每个任务直至连接释放，包括已经撤下的菜单。"""
        task = asyncio.create_task(self._run(backend, root), name="file-search")
        self._session = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, backend: FileSearchPort, root: Path) -> None:
        """合并连续按键，只把当前菜单和当前查询的快照交给编辑器。"""
        task = asyncio.current_task()
        submitted = ""

        def publish(query: str, matches: tuple[FileSearchMatch, ...]) -> None:
            """等待期间允许多批结果替换同一页候选。"""
            if task is not self._session or query != self._query or self._changed.is_set():
                return
            visible = matches[:FILE_SEARCH_RESULT_LIMIT]
            if self._waiting or visible != self._matches:
                self._matches = visible
                self._waiting = False
                self._refresh()

        try:
            if task is not self._session:
                return
            async with backend.open(root, publish) as search:
                if task is not self._session:
                    return
                self._connected = True
                while task is self._session:
                    await self._changed.wait()
                    await asyncio.sleep(0)
                    self._changed.clear()
                    submitted = self._query
                    await search(submitted)
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            observe_exception("file_search.failed", error, level="WARNING")
            if task is self._session:
                self._session = None
                self._connected = False
                if submitted and submitted != self._query:
                    self._start(backend, root)
                    return
                self._matches = ()
                self._waiting = False
                self._refresh()

    def cancel(self) -> None:
        """立即撤下旧快照，连接建立中的任务自行退出并回收资源。"""
        if self._session is not None and self._connected:
            self._session.cancel()
        self._session = None
        self._connected = False
        self._query = ""
        self._matches = ()
        self._waiting = False

    async def close(self) -> None:
        """关闭补全菜单，等待仍在启动或退出的连接回收。"""
        self.cancel()
        if self._tasks:
            await asyncio.wait(self._tasks)

    def empty_message(self, text: str) -> str:
        """返回当前查询的加载或空结果提示。"""
        token = skill_query_token(text)
        if self._waiting and token and token.startswith("@") and _normalize_query(token[1:]) == self._query:
            return "loading..."
        return "no matches"

    def match_indices(
        self,
        relative: str,
        display_name: str,
        query: str,
    ) -> tuple[int, ...] | None:
        """把相对路径中的命中位置投影到文件名列。"""
        if _normalize_query(query) != self._query:
            return None
        path = relative.replace(os.sep, "/")
        match = next((item for item in self._matches if item.relative == path), None)
        if match is None:
            return None
        start = len(path) - len(display_name)
        return tuple(i - start for i in match.indices if start <= i < len(path)) or None


def file_category(meta_text: str) -> str | None:
    """返回候选说明末尾的文件类型标签。"""
    _parent, separator, category = str(meta_text or "").strip().rpartition("  ")
    if separator and category in {"File", "Dir"}:
        return category
    return None


def _completion(token: str, match: FileSearchMatch) -> Completion:
    """按平台分隔符插入路径，菜单只显示文件名和父目录。"""
    relative = match.relative.replace("/", os.sep)
    parent, _, name = relative.rpartition(os.sep)
    folder = parent + os.sep if parent else "./"
    return Completion(
        f"{relative} ",
        start_position=-len(token),
        display=name,
        display_meta=f"{folder}  {'Dir' if match.is_directory else 'File'}",
    )


def _normalize_query(value: str) -> str:
    """统一查询中的平台路径分隔符。"""
    return str(value or "").replace("\\", "/")


if __name__ == '__main__':
    pass
