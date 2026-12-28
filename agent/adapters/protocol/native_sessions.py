# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import contextlib
import sqlite3
import typing
from dataclasses import (
    dataclass,
    field,
)

from agent.adapters.protocol.native_config import NativeRuntime
from agent.domain.transcripts import TranscriptReplay
from agent.ports.conversation import ConversationHistoryPort
from agent.ports.session_deletion import (
    ThreadDeletionReceipt,
    ThreadDeletionRequest,
    ThreadDeletionError,
)
from agent.ports.transcript import TranscriptFactory
from agent.protocol.commands import (
    ConversationForkReceipt,
    ForkPrompt,
    SteerTurnInput,
)
from protocol.schema.identifiers import (
    new_cid,
    new_sid,
)


@dataclass(frozen=True, slots=True)
class NativeSessions:
    """持有本地会话的分支和删除操作，内核线程仅按已保存的关联定位。"""

    runtime: NativeRuntime
    history: ConversationHistoryPort
    workspace: typing.Callable[[], str]
    writer: TranscriptFactory
    path: typing.Callable[[str], str]
    controls: dict[tuple[str, str, str], typing.Callable[[SteerTurnInput], typing.Awaitable[bool | None]]] = field(default_factory=dict)

    async def steer(self, cid: str, sid: str, turn_id: str, value: SteerTurnInput) -> bool | None:
        """将文本引导送至活动轮次，含附件或额外上下文的输入留给下一轮。"""
        submit = self.controls.get((cid, sid, turn_id))
        if submit is None or value.attachments or value.extras or not value.text:
            return False
        return await submit(value)

    async def status(self, cid: str, sid: str, turn_id: str) -> str | None:
        """优先核对本地终态，未正常收尾时按 SDK 回执读取历史。"""
        for entry in reversed(self.history.read_transcript(sid)):
            if entry.turn_id == turn_id and entry.event in {"turn.completed", "turn.failed", "turn.interrupted"}:
                return entry.event.split(".")[1]
        if not (self.runtime.home / "threads.sqlite3").is_file():
            return None
        from agent_runtime import (
            AgentRuntimeError,
            AsyncAgentRuntimeClient,
            ReceiptStore,
        )
        with contextlib.closing(sqlite3.connect(self.runtime.home / "threads.sqlite3")) as db:
            row = db.execute(
                "SELECT tid FROM threads WHERE cid=? AND sid=? AND cwd=?", (cid, sid, self.workspace()),
            ).fetchone()
        if row is None:
            return None
        with ReceiptStore(str(self.runtime.home / "receipts.sqlite3")) as store:
            if store.turn(row[0], turn_id) is None:
                return None
            config = self.runtime.configure(self.workspace(), {}, store, operation="management")
            try:
                async with AsyncAgentRuntimeClient(config) as client:
                    await client.initialize()
                    turn = await client.reconcile_turn(row[0], turn_id)
                    return turn.status.value if turn is not None else None
            except AgentRuntimeError:
                return None

    async def fork_session(
        self, *, cid: str, sid: str, request_id: str,
        prompt_source: typing.Literal["none", "server", "client"], before_turn_id: str | None = None,
    ) -> ConversationForkReceipt:
        """复制边界前的消息，分支首次运行时按标准历史格式导入独立线程。"""
        entries = TranscriptReplay(self.history.read_transcript(sid)).build()
        prompt = None
        copied = []
        for entry in entries:
            if entry.event != "message.created" or entry.actor not in ("user", "assistant"):
                continue
            if before_turn_id and entry.turn_id == before_turn_id:
                if entry.actor == "user":
                    prompt = ForkPrompt(
                        str(entry.payload.get("content") or ""),
                        tuple(entry.payload.get("attachments") or ()), entry.payload.get("extras") or {},
                    )
                break
            copied.append(entry)
        if before_turn_id and prompt is None:
            raise ValueError("无法在本地历史中定位分支边界")
        self.runtime.home.mkdir(parents=True, exist_ok=True)
        key = (cid, sid, before_turn_id, prompt_source)
        with contextlib.closing(sqlite3.connect(self.runtime.home / "forks.sqlite3")) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS forks (
                request_id TEXT PRIMARY KEY, cid TEXT, sid TEXT, boundary TEXT, source TEXT,
                target TEXT, session TEXT, items INTEGER, turns INTEGER
            )""")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT cid,sid,boundary,source,target,session,items,turns FROM forks WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if row:
                if row[:4] != key:
                    raise ValueError("分支请求与已保存的会话或边界不一致")
                target, session, items, turns = row[4:]
            else:
                target = new_cid()
                session = new_sid(target)
                path = self.path(session)
                for entry in copied:
                    sink = self.writer(path, session_id=session, turn_id=entry.turn_id)
                    sink.open()
                    try:
                        sink.append(entry.event, actor=entry.actor, payload=dict(entry.payload))
                    finally:
                        sink.close()
                items = len(copied)
                turns = len({entry.turn_id for entry in copied})
                db.execute(
                    "INSERT INTO forks VALUES (?,?,?,?,?,?,?,?,?)",
                    (request_id, *key, target, session, items, turns),
                )
        return ConversationForkReceipt(
            request_id, cid, sid, prompt_source, target, session, items,
            turns, before_turn_id, prompt if prompt_source == "server" else None,
        )

    async def delete(self, request: ThreadDeletionRequest) -> ThreadDeletionReceipt:
        """先请求内核删除对应线程，确认后再允许清理本地索引。"""
        path = self.runtime.home / "threads.sqlite3"
        if path.exists():
            try:
                with contextlib.closing(sqlite3.connect(path)) as db:
                    for target in request.targets:
                        rows = db.execute(
                            "SELECT tid FROM threads WHERE cid=? AND sid=?", (target.cid, target.sid),
                        ).fetchall()
                        for (tid,) in rows:
                            await self._delete_thread(tid)
                            with db:
                                db.execute(
                                    "DELETE FROM threads WHERE cid=? AND sid=? AND tid=?",
                                    (target.cid, target.sid, tid),
                                )
            except (ImportError, sqlite3.Error, OSError, ValueError) as exc:
                raise ThreadDeletionError(outcome="unknown", code="local_delete_failed") from exc
        return self._finish_deletion(request)

    def _finish_deletion(self, request: ThreadDeletionRequest) -> ThreadDeletionReceipt:
        """清理分支记录后确认删除，允许中断后继续完成。"""
        forks = self.runtime.home / "forks.sqlite3"
        if forks.exists():
            try:
                with contextlib.closing(sqlite3.connect(forks)) as db, db:
                    for target in request.targets:
                        db.execute(
                            "DELETE FROM forks WHERE (cid=? AND sid=?) OR (target=? AND session=?)",
                            (target.cid, target.sid, target.cid, target.sid),
                        )
            except sqlite3.Error as exc:
                raise ThreadDeletionError(outcome="unknown", code="fork_cleanup_failed") from exc
        return ThreadDeletionReceipt(request.request_id, request.root, request.targets)

    async def _delete_thread(self, tid: str) -> None:
        """向本地进程提交已知线程标识，无需配置模型。"""
        from agent_runtime import (
            AgentRuntimeError,
            AsyncAgentRuntimeClient,
            ReceiptStore,
        )
        from agent_runtime.generated.v2_all import ThreadDeleteResponse

        with ReceiptStore() as store:
            config = self.runtime.configure(self.workspace(), {}, store, operation="management")
            try:
                async with AsyncAgentRuntimeClient(config) as client:
                    await client.initialize()
                    await client.request("thread/delete", {"threadId": tid}, response_model=ThreadDeleteResponse)
            except AgentRuntimeError as exc:
                raise ThreadDeletionError(outcome="unknown", code="thread_delete_failed") from exc

    async def recover(self, request: ThreadDeletionRequest) -> ThreadDeletionReceipt:
        """仅当原计划的全部线程关联均已清除时确认删除。"""
        path = self.runtime.home / "threads.sqlite3"
        if path.exists():
            try:
                with contextlib.closing(sqlite3.connect(path)) as db:
                    for target in request.targets:
                        row = db.execute(
                            "SELECT 1 FROM threads WHERE cid=? AND sid=?", (target.cid, target.sid),
                        ).fetchone()
                        if row:
                            raise ThreadDeletionError(outcome="unknown", code="local_delete_pending")
            except sqlite3.Error as exc:
                raise ThreadDeletionError(outcome="unknown", code="thread_lookup_failed") from exc
        return self._finish_deletion(request)


if __name__ == '__main__':
    pass
