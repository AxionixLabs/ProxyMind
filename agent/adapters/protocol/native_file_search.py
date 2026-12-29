# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import os
import typing
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel
from wcwidth import iter_graphemes

from agent.adapters.protocol.native_config import NativeRuntime
from agent.ports.workspace import (
    FileSearchMatch,
    FileSearchQuery,
)

if typing.TYPE_CHECKING:
    from agent_runtime.generated.v2_all import FuzzyFileSearchResult

_SEARCH_PAGE_SIZE = 50
_SEARCH_TIMEOUT = 5.0


def _literal_query(text: str) -> str:
    """将路径作为模糊搜索文本，转义首尾可能改变匹配语义的操作符。"""
    query = text.replace("/", os.sep)
    if query.startswith(("!", "^", "'")):
        query = "\\" + query
    if query.endswith("$"):
        query = query[:-1] + "\\$"
    return query


def _match(root: Path, item: "FuzzyFileSearchResult") -> FileSearchMatch | None:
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


@dataclass(frozen=True, slots=True)
class NativeFileSearch:
    """为一次补全菜单持有独立管理连接，不创建对话或携带模型凭据。"""

    runtime: NativeRuntime

    @contextlib.asynccontextmanager
    async def open(self, root: Path) -> typing.AsyncIterator[FileSearchQuery]:
        """经正式搜索接口读取工作区候选，退出菜单时回收内核连接。"""
        from agent_runtime import (
            AgentRuntimeError,
            AsyncAgentRuntimeClient,
            ReceiptStore,
        )
        from agent_runtime.generated.v2_all import FuzzyFileSearchResult

        class SearchResult(BaseModel):
            files: list[FuzzyFileSearchResult]

        async def fetch(query: str) -> list[FuzzyFileSearchResult]:
            """保留内核返回的相关性顺序。"""
            result = await client.request(
                "fuzzyFileSearch", {"roots": [str(root)], "query": query}, response_model=SearchResult,
            )
            return result.files

        async def search(text: str) -> tuple[FileSearchMatch, ...]:
            """仅在 Git 元数据占用满页名额时补查，保留首轮文件名排序。"""
            query = _literal_query(text)
            files = await fetch(query)
            matches = {m.relative: m for item in files if (m := _match(root, item)) is not None}
            if len(files) >= _SEARCH_PAGE_SIZE and len(matches) < len(files):
                # Nucleo 中反斜杠会转义其后的空格，Windows 的目录排除词须放末尾。
                exclude = "!^.git$ !/.git$ !/.git/ !^.git/" if os.sep == "/" else "!^.git$ !\\.git$ !.git\\"
                for item in await fetch(f"{query} {exclude}"):
                    match = _match(root, item)
                    if match is not None:
                        matches.setdefault(match.relative, match)
            return tuple(matches.values())

        with ReceiptStore() as receipts:
            async with asyncio.timeout(_SEARCH_TIMEOUT):
                config = await self.runtime.configure(str(root), {}, receipts, operation="management")
            config.request_timeout = _SEARCH_TIMEOUT
            config.experimental_api = False
            try:
                async with AsyncAgentRuntimeClient(config) as client:
                    await client.initialize()
                    yield search
            except AgentRuntimeError as error:
                raise RuntimeError("工作区文件搜索失败") from error


if __name__ == '__main__':
    pass
