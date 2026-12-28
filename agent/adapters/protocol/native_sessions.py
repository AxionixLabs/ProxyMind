# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import contextlib
import sqlite3
import typing
from dataclasses import (
    dataclass,
    field,
)
from pathlib import Path

from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_extensions import with_mcp_environment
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


if typing.TYPE_CHECKING:
    from agent_runtime import (
        AsyncAgentRuntimeClient,
        ReceiptStore,
    )
    from agent.protocol.json_value import ThawedJsonValue


@dataclass(frozen=True, slots=True)
class ThreadBinding:
    """在同一宿主状态目录持久关联工作区、会话和内核线程。"""

    home: Path
    cwd: str
    cid: str
    sid: str

    def resolve(self, candidate: str | None = None) -> str | None:
        """首次绑定采用唯一约束，竞争失败的调用不能向另一线程提交。"""
        with contextlib.closing(sqlite3.connect(self.home / "threads.sqlite3")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS threads (cwd TEXT, cid TEXT, sid TEXT, tid TEXT NOT NULL, PRIMARY KEY(cwd,cid,sid))")
            key = (self.cwd, self.cid, self.sid)
            if candidate:
                db.execute("INSERT INTO threads VALUES (?,?,?,?)", (*key, candidate))
            row = db.execute("SELECT tid FROM threads WHERE cwd=? AND cid=? AND sid=?", key).fetchone()
            return str(row[0]) if row else None


@dataclass(frozen=True, slots=True)
class NativeSessions:
    """持有本地会话的分支和删除操作，内核线程仅按已保存的关联定位。"""

    runtime: NativeRuntime
    history: ConversationHistoryPort
    workspace: typing.Callable[[], str]
    writer: TranscriptFactory
    path: typing.Callable[[str], str]
    active_threads: dict[str, tuple[str, AsyncAgentRuntimeClient]] = field(default_factory=dict)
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

    def _boundary(self, store: ReceiptStore, tid: str, turn_id: str) -> str:
        """沿分支来源查找原始轮次回执，不能把宿主消息标识当作内核轮次标识。"""
        visited = set()
        with contextlib.closing(sqlite3.connect(self.runtime.home / "forks.sqlite3")) as db:
            while tid not in visited:
                visited.add(tid)
                receipt = store.turn(tid, turn_id)
                if receipt and receipt.turn_id:
                    return receipt.turn_id
                row = db.execute("SELECT parent FROM lineage WHERE child=?", (tid,)).fetchone()
                if not row:
                    break
                tid = row[0]
        raise ValueError("分支边界缺少已确认的内核轮次")

    async def _fork_thread(self, cwd: str, tid: str, before: str | None) -> str:
        """仅让内核复制线程上下文和工具调用，不在分支时触发推理。"""
        from agent_runtime import (
            AgentRuntimeError,
            AsyncAgentRuntimeClient,
            ReceiptStore,
        )

        preferences = self.runtime.active_preferences
        with ReceiptStore(str(self.runtime.home / "receipts.sqlite3")) as store:
            config = self.runtime.configure(cwd, preferences() if preferences else {}, store, operation="fork")
            params: dict[str, ThawedJsonValue] = {"cwd": cwd, "sandbox": "read-only", "approvalPolicy": "never"}
            extensions = self.runtime.extensions(cwd)
            if extensions:
                params["config"] = extensions
                config = with_mcp_environment(config, extensions)
            if before:
                params["beforeTurnId"] = self._boundary(store, tid, before)
            try:
                async with AsyncAgentRuntimeClient(config) as client:
                    await client.initialize()
                    return (await client.thread_fork(tid, params)).thread.id
            except AgentRuntimeError as error:
                raise RuntimeError(f"内核分支未确认 · {error}") from error

    async def fork_session(
        self, *, cid: str, sid: str, request_id: str,
        prompt_source: typing.Literal["none", "server", "client"], before_turn_id: str | None = None,
    ) -> ConversationForkReceipt:
        """复制展示消息，已有线程的执行历史交给内核分支，未确认的请求禁止重放。"""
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
        cwd = self.workspace()
        source = ThreadBinding(self.runtime.home, cwd, cid, sid).resolve()
        with contextlib.closing(sqlite3.connect(self.runtime.home / "forks.sqlite3")) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS forks (
                request_id TEXT PRIMARY KEY, cid TEXT, sid TEXT, boundary TEXT, source TEXT,
                target TEXT, session TEXT, items INTEGER, turns INTEGER
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS lineage (child TEXT PRIMARY KEY, parent TEXT NOT NULL, sid TEXT)")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT cid,sid,boundary,source,target,session,items,turns FROM forks WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if row:
                if row[:4] != key:
                    raise ValueError("分支请求与已保存的会话或边界不一致")
                target, session, items, turns = row[4:]
                if items is None:
                    raise RuntimeError("上次分支尚未确认，已阻止重复创建")
            else:
                target = new_cid()
                session = new_sid(target)
                db.execute(
                    "INSERT INTO forks VALUES (?,?,?,?,?,?,?,NULL,NULL)",
                    (request_id, *key, target, session),
                )
                db.commit()
                if source:
                    child = await self._fork_thread(cwd, source, before_turn_id)
                    ThreadBinding(self.runtime.home, cwd, target, session).resolve(child)
                    db.execute("INSERT INTO lineage VALUES (?,?,?)", (child, source, session))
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
                    "UPDATE forks SET items=?,turns=? WHERE request_id=?",
                    (items, turns, request_id),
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
                    db.execute("CREATE TABLE IF NOT EXISTS lineage (child TEXT PRIMARY KEY, parent TEXT NOT NULL, sid TEXT)")
                    for target in request.targets:
                        db.execute("UPDATE lineage SET sid=NULL WHERE sid=?", (target.sid,))
                        db.execute(
                            "DELETE FROM forks WHERE (cid=? AND sid=?) OR (target=? AND session=?)",
                            (target.cid, target.sid, target.cid, target.sid),
                        )
                    # 保留存活分支仍需追溯的祖先，仅清理不可达的中间映射。
                    db.execute("""
                        WITH RECURSIVE live(tid) AS (
                            SELECT child FROM lineage WHERE sid IS NOT NULL
                            UNION SELECT parent FROM lineage JOIN live ON child=live.tid
                        )
                        DELETE FROM lineage WHERE child NOT IN (SELECT tid FROM live)
                    """)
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
