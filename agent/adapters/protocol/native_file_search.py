# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import contextlib
import os
import typing
import uuid
from dataclasses import (
    dataclass,
    field,
)
from pathlib import Path

from pydantic import BaseModel
from wcwidth import iter_graphemes

from agent.adapters.protocol.native_config import NativeRuntime
from agent.ports.workspace import (
    FileSearchMatch,
    FileSearchQuery,
    FileSearchUpdate,
)

if typing.TYPE_CHECKING:
    from agent_runtime import AsyncAgentRuntimeClient
    from agent_runtime.generated.v2_all import FuzzyFileSearchResult

_SEARCH_PAGE_SIZE = 50
_SEARCH_TIMEOUT = 5.0
_EMPTY_RESULT_GRACE_SEC = 0.05


def _literal_query(text: str) -> str:
    """将路径作为模糊搜索文本，转义首尾可能改变匹配语义的操作符。"""
    query = text.replace("/", os.sep)
    if query.startswith(("!", "^", "'")):
        query = "\\" + query
    if query.endswith("$"):
        query = query[:-1] + "\\$"
    return query


def _match(root: Path, item: FuzzyFileSearchResult) -> FileSearchMatch | None:
    """校验单根候选，将内核字素序号换算为相对路径的字符下标。"""
    path = Path(item.path)
    if Path(item.root) != root or path.anchor or not path.parts or ".." in path.parts:
        return None
    if any(part.casefold() == ".git" for part in path.parts):
        return None
    relative = path.as_posix()
    hits = {index.root for index in item.indices or ()}
    indices: list[int] = []
    offset = 0
    for position, cluster in enumerate(iter_graphemes(relative)):
        if position in hits:
            indices.extend(range(offset, offset + len(cluster)))
        offset += len(cluster)
    return FileSearchMatch(relative, item.match_type.value == "directory", tuple(indices))


class _Acknowledgement(BaseModel):
    """搜索会话的启停和查询更新只返回空确认。"""


@dataclass(slots=True)
class _SearchSession:
    """每个菜单只消费一条通知流，索引构建和用户输入可同时推进。"""

    client: AsyncAgentRuntimeClient
    root: Path
    publish: FileSearchUpdate
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    text: str = ""
    query: str = ""
    indexed: bool = False
    failed: bool = False
    overflow: bool = False
    snapshot: tuple[FileSearchMatch, ...] | None = None
    waiting: asyncio.TimerHandle | None = None

    def stop_waiting(self) -> None:
        """撤销上一查询的首屏超时，避免清空后续查询的候选。"""
        if self.waiting is not None:
            self.waiting.cancel()
            self.waiting = None

    async def _send(self, query: str) -> None:
        """只等待查询登记，不等待文件遍历或排序。"""
        self.query = query
        await self.client.request(
            "fuzzyFileSearch/sessionUpdate", {"sessionId": self.session_id, "query": query},
            response_model=_Acknowledgement,
        )

    async def search(self, text: str) -> None:
        """替换当前查询，旧词的补查也不能覆盖新输入。"""
        async with self.lock:
            if self.failed:
                raise RuntimeError("工作区文件搜索连接已关闭")
            self.stop_waiting()
            self.text = text
            self.overflow = False
            self.snapshot = None
            await self._send(_literal_query(text))
            # 通知丢失时结束加载提示。若遍历仍在进行，后续有效快照依然可见。
            self.waiting = asyncio.get_running_loop().call_later(_SEARCH_TIMEOUT, self.publish, text, ())

    async def _flush(self) -> None:
        """首批可见结果立即发布，遍历结束后再补查被 Git 元数据挤出首页的文件。"""
        if self.snapshot is None:
            return
        if self.snapshot:
            self.stop_waiting()
            self.publish(self.text, self.snapshot)
        elif self.indexed and not self.overflow:
            # 完成通知与最后的结果可交错，仅合并空快照。换词、关闭或非空结果都撤销本次发布。
            self.stop_waiting()
            self.waiting = asyncio.get_running_loop().call_later(_EMPTY_RESULT_GRACE_SEC, self.publish, self.text, ())
        if self.indexed and self.overflow:
            # Windows 的反斜杠会转义其后的空格，目录排除词须放末尾。
            exclude = "!^.git$ !/.git$ !/.git/ !^.git/" if os.sep == "/" else "!^.git$ !\\.git$ !.git\\"
            self.overflow = False
            await self._send(f"{self.query} {exclude}")

    async def observe(self) -> None:
        """仅处理同一会话的快照。完成通知不含查询词，不能作为某次查询的结束标记。"""
        from agent_runtime import AgentRuntimeError
        from agent_runtime.generated.v2_all import (
            FuzzyFileSearchSessionCompletedNotification,
            FuzzyFileSearchSessionUpdatedNotification,
        )

        try:
            while True:
                event = (await self.client.next_notification()).payload
                async with self.lock:
                    if isinstance(event, FuzzyFileSearchSessionCompletedNotification):
                        if event.session_id == self.session_id and not self.indexed:
                            self.indexed = True
                            if not self.snapshot or self.overflow:
                                await self._flush()
                    elif isinstance(event, FuzzyFileSearchSessionUpdatedNotification):
                        if not self.text or event.session_id != self.session_id or event.query != self.query:
                            continue
                        if not event.files and self.snapshot:
                            continue
                        supplement = self.query != _literal_query(self.text)
                        matches = {item.relative: item for item in self.snapshot or ()} if supplement else {}
                        for item in event.files:
                            if match := _match(self.root, item):
                                matches.setdefault(match.relative, match)
                        self.snapshot = tuple(matches.values())
                        self.overflow = (
                            not supplement and len(event.files) >= _SEARCH_PAGE_SIZE and len(matches) < len(event.files)
                        )
                        await self._flush()
        except (AgentRuntimeError, OSError, ValueError):
            self.failed = True
            self.stop_waiting()
            if self.text:
                self.publish(self.text, self.snapshot or ())


@dataclass(frozen=True, slots=True)
class NativeFileSearch:
    """为一次补全菜单持有独立管理连接，不创建对话或携带模型凭据。"""

    runtime: NativeRuntime

    @contextlib.asynccontextmanager
    async def open(self, root: Path, publish: FileSearchUpdate) -> typing.AsyncIterator[FileSearchQuery]:
        """每个菜单只创建一个搜索索引，后续按键仅更新查询。"""
        from agent_runtime import (
            AgentRuntimeError,
            AsyncAgentRuntimeClient,
            ReceiptStore,
        )

        with ReceiptStore() as receipts:
            async with asyncio.timeout(_SEARCH_TIMEOUT):
                config = await self.runtime.configure(str(root), {}, receipts, operation="management")
            config.request_timeout = _SEARCH_TIMEOUT
            config.experimental_api = True
            try:
                async with AsyncAgentRuntimeClient(config) as client:
                    await client.initialize()
                    session = _SearchSession(client, root, publish)
                    await client.request(
                        "fuzzyFileSearch/sessionStart", {"sessionId": session.session_id, "roots": [str(root)]},
                        response_model=_Acknowledgement,
                    )
                    observer = asyncio.create_task(session.observe(), name="file-search-notifications")
                    try:
                        yield session.search
                    finally:
                        session.stop_waiting()
                        observer.cancel()
                        try:
                            await client.request(
                                "fuzzyFileSearch/sessionStop", {"sessionId": session.session_id},
                                response_model=_Acknowledgement,
                            )
                        finally:
                            with contextlib.suppress(asyncio.CancelledError):
                                await observer
            except AgentRuntimeError as error:
                raise RuntimeError("工作区文件搜索失败") from error


if __name__ == '__main__':
    pass
