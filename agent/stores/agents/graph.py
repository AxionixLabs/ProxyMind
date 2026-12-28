# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from agent.ports.session_deletion import (
    LocalDeletionTarget,
    SessionDeletionConflict,
    ThreadDeletionTarget,
)
from protocol.schema.identifiers import valid_session_ids


@dataclass(frozen=True, slots=True)
class HistoricalAgentIndex:
    """仅在删除历史会话时读取旧线程坐标，不创建数据库或恢复运行状态。"""

    db_path: Path

    @staticmethod
    def _read(db: sqlite3.Connection, sid: str) -> tuple[ThreadDeletionTarget, ...]:
        """校验归属与身份，损坏的记录必须阻止删除。"""
        row = db.execute(
            "SELECT payload FROM agent_graph_checkpoints WHERE root_session_id = ?", (sid,),
        ).fetchone()
        if row is None:
            return ()
        payload = json.loads(row[0])
        if not isinstance(payload, dict) or payload.get("root_session_id") != sid:
            raise SessionDeletionConflict("invalid historical root")
        records = payload.get("records")
        if not isinstance(records, list):
            raise SessionDeletionConflict("invalid historical children")
        children = []
        for record in records:
            thread = record.get("thread") if isinstance(record, dict) else None
            agent = thread.get("agent") if isinstance(thread, dict) else None
            if not isinstance(agent, dict) or agent.get("root_session_id") != sid:
                raise SessionDeletionConflict("invalid historical child owner")
            cid, child = thread.get("cid"), thread.get("sid")
            if not isinstance(cid, str) or not isinstance(child, str) or not valid_session_ids(cid, child) or child == sid:
                raise SessionDeletionConflict("invalid historical child identity")
            children.append(ThreadDeletionTarget(cid, child))
        return tuple(dict.fromkeys(children))

    def descendants(self, sid: str) -> tuple[ThreadDeletionTarget, ...]:
        """读取旧版宿主曾为子任务单独创建的会话身份。"""
        if not self.db_path.is_file():
            return ()
        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return self._read(db, sid)

    def delete_sessions(self, targets: tuple[LocalDeletionTarget, ...]) -> None:
        """只移除范围完整的历史快照和其中的邮箱。"""
        if not self.db_path.is_file():
            return
        coordinates = {(target.cid, target.sid) for target in targets}
        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            for target in targets:
                if any((item.cid, item.sid) not in coordinates for item in self._read(db, target.sid)):
                    raise SessionDeletionConflict("agent graph contains undeleted child sessions")
            db.executemany(
                "DELETE FROM agent_graph_checkpoints WHERE root_session_id = ?",
                ((target.sid,) for target in targets),
            )


if __name__ == '__main__':
    pass
