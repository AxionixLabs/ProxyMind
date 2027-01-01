# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import typing
from dataclasses import dataclass

from agent.adapters.protocol.native_callbacks import Payload
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_extensions import (
    verify_hooks,
    with_mcp_environment,
)
from agent.adapters.protocol.native_history import recent_turns
from agent.adapters.protocol.native_sessions import (
    NativeSessions,
    ThreadBinding,
    resume_thread,
)
from agent.application.turns.compact_result import CompactEvent
from agent.protocol.failures import failure_message

if typing.TYPE_CHECKING:
    from protocol.schema.eidos import ContextCompactionThreadItem


def compaction_latency(item: ContextCompactionThreadItem) -> int | None:
    """仅在内核提供起止时间时计算压缩耗时。"""
    if item.started_at_ms is None or item.completed_at_ms is None:
        return None
    return max(0, item.completed_at_ms - item.started_at_ms)


@dataclass(frozen=True, slots=True)
class NativeCompaction:
    """手动压缩当前工作区已绑定的本地线程。"""

    runtime: NativeRuntime
    cwd: str
    sessions: NativeSessions | None = None

    async def stream(self, *, cid: str, sid: str, pref_config: Payload) -> typing.AsyncIterator[CompactEvent]:
        """只压缩已绑定的线程，以本次新增的压缩记录确认终态。"""
        if not self.runtime.home.is_dir():
            yield CompactEvent("failed", error_type="empty_history")
            return
        binding = ThreadBinding(self.runtime.home, self.cwd, cid, sid)
        tid = binding.resolve()
        if not tid:
            yield CompactEvent("failed", error_type="empty_history")
            return
        from protocol.eidos.client import (
            EidosError,
            EidosClient,
            ReceiptStore,
        )
        from protocol.eidos.errors import JsonRpcError
        from protocol.schema.eidos import (
            ContextCompactionThreadItem,
            ThreadStatusChangedNotification,
        )

        if self.sessions is not None:
            await self.sessions.close_session(cid, sid)
        yield CompactEvent("started", cid=cid, sid=sid)
        attempted = False
        history = None
        try:
            with ReceiptStore(str(self.runtime.home / "receipts.sqlite3")) as store:
                config = await self.runtime.configure(self.cwd, pref_config, store, operation="compact")
                extensions = self.runtime.extensions(self.cwd)
                async with EidosClient(with_mcp_environment(config, extensions)) as client:
                    await client.initialize()
                    await resume_thread(
                        client, tid, config, {"sandbox": "read-only", "approvalPolicy": "never"}, extensions,
                    )
                    await verify_hooks(client, tid, extensions)
                    previous = await anext(recent_turns(client, tid, limit=1), None)
                    attempted = True
                    try:
                        await client.thread_compact(tid)
                    except JsonRpcError:
                        attempted = False
                        raise
                    # 协议客户端将轮次事件隔离在专用队列，压缩接口只返回空回执。
                    active = False
                    async with asyncio.timeout(180):
                        while True:
                            event = (await client.next_notification()).payload
                            if not isinstance(event, ThreadStatusChangedNotification) or event.thread_id != tid:
                                continue
                            active = active or event.status.root.type == "active"
                            if active and event.status.root.type == "idle":
                                break
                    history = []
                    async with asyncio.timeout(10):
                        async for current in recent_turns(client, tid, limit=4, full=True):
                            if previous is not None and current.id == previous.id:
                                break
                            history.append(current)
                            if any(isinstance(i.root, ContextCompactionThreadItem) for i in current.items):
                                break
        except (EidosError, OSError, ValueError, RuntimeError) as exc:
            if history is None:
                if attempted:
                    yield CompactEvent("unknown", cid=cid, sid=sid, message="压缩结果待确认")
                else:
                    yield CompactEvent("failed", cid=cid, sid=sid, message=failure_message(exc))
                return

        for turn in history:
            item = next((i.root for i in turn.items if isinstance(i.root, ContextCompactionThreadItem)), None)
            if item is None:
                continue
            if turn.status.value == "inProgress":
                break
            yield CompactEvent(
                "completed" if turn.status.value == "completed" else "failed",
                cid=cid, sid=sid, turn_id=turn.id, item_id=item.id,
                latency_ms=compaction_latency(item), message=turn.error.message if turn.error else "",
            )
            return
        yield CompactEvent("unknown", cid=cid, sid=sid, message="未找到压缩完成记录")


if __name__ == '__main__':
    pass
