# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import hashlib
import json
import sqlite3
import typing
from dataclasses import dataclass
from types import TracebackType

from protocol.schema.json_value import JsonObject
from protocol.eidos.errors import EidosError


@dataclass(frozen=True, slots=True)
class TurnSubmission:
    """仅首次提交者持有实时事件流。"""

    turn_id: str | None
    submitted: bool


@dataclass(frozen=True, slots=True)
class Receipt:
    """持久化结果标识，不记录提示词、凭据或工具输出。"""

    state: str
    turn_id: str | None


def digest(data: JsonObject) -> str:
    """沿用已写入回执的规范化算法，保证升级前后的提交可对账。"""
    encoded = json.dumps(data, separators=(",", ":"), sort_keys=True, allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


class ReceiptStore:
    """在连接所属事件循环中使用，提交前先持久占位，断线后禁止盲重试。"""

    def __init__(self, path: str = ":memory:") -> None:
        """复用历史数据库，独立连接通过数据库唯一键互斥。"""
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS receipts (kind TEXT NOT NULL, thread TEXT NOT NULL, "
            "token TEXT NOT NULL, fingerprint TEXT NOT NULL, state TEXT NOT NULL, turn TEXT, "
            "result TEXT, PRIMARY KEY(kind, thread, token))"
        )

    def __enter__(self) -> typing.Self:
        """会话所有者管理回执库的生命周期。"""
        return self

    def __exit__(self, *_: BaseException | type[BaseException] | TracebackType | None) -> None:
        """释放本地连接。"""
        self.close()

    def close(self) -> None:
        """结束数据库访问。"""
        self.db.close()

    def claim(self, key: tuple[str, str, str], params: JsonObject) -> Receipt | None:
        """相同键与内容只允许发送一次，未收到回执也不可重投。"""
        if not all(part.strip() for part in key):
            raise ValueError("缺少回执标识")
        fingerprint = digest(params)
        row = self.db.execute(
            "INSERT INTO receipts(kind,thread,token,fingerprint,state) VALUES(?,?,?,?,'unknown') "
            "ON CONFLICT(kind,thread,token) DO NOTHING", (*key, fingerprint),
        )
        if row.rowcount == 1:
            return None
        saved = self.db.execute(
            "SELECT fingerprint,state,turn FROM receipts WHERE kind=? AND thread=? AND token=?", key,
        ).fetchone()
        if not saved or saved[0] != fingerprint:
            raise EidosError("提交内容与原回执不一致")
        return Receipt(saved[1], saved[2])

    def record(self, key: tuple[str, str, str], state: str, turn_id: str, result: JsonObject) -> None:
        """只更新已登记请求，保留结果摘要。"""
        if self.db.execute(
            "UPDATE receipts SET state=?,turn=?,result=? WHERE kind=? AND thread=? AND token=?",
            (state, turn_id, digest(result), *key),
        ).rowcount != 1:
            raise EidosError("未登记的提交")

    def turn(self, thread_id: str, token: str) -> Receipt | None:
        """获取本地请求对应的内核轮次。"""
        row = self.db.execute(
            "SELECT state,turn FROM receipts WHERE kind='turn' AND thread=? AND token=?", (thread_id, token),
        ).fetchone()
        return Receipt(*row) if row else None


if __name__ == '__main__':
    pass
