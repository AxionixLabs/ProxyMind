# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import contextlib
import typing
from dataclasses import (
    dataclass,
    replace,
)

from pydantic import (
    BaseModel,
    Field,
)

from agent.adapters.protocol.native_history import recorded_turn
from agent.adapters.protocol.native_sessions import (
    NativeSessions,
    ThreadBinding,
)
from agent.application.turns.execution import TurnExecution
from agent.application.turns.run_result import RunResult
from agent.ports.conversation import (
    GoalSnapshot,
    TimelineRecord,
)
from protocol.schema.stream_events import MarkerEvent

if typing.TYPE_CHECKING:
    from agent_runtime import AsyncAgentRuntimeClient
    from agent.adapters.protocol.native import NativeOutput


class _ItemKind(BaseModel):
    """仅接收时间线条目类型，不加载工具参数和消息正文。"""

    type: str


class _TimelineEvent(BaseModel):
    """按内核实际输出的驼峰字段校验时间线索引。"""

    position: int = Field(ge=0)
    type: typing.Literal["turnStarted", "turnCompleted", "item", "realtime"]
    turn_id: str | None = Field(alias="turnId", default=None)
    item: _ItemKind | None = None
    status: str | None = None


class _TimelinePage(BaseModel):
    """单页时间线，保留内核返回的顺序。"""

    data: list[_TimelineEvent]


@dataclass(frozen=True, slots=True)
class NativeTasks:
    """借用所属会话的连接管理目标和读取任务，离线查询只打开管理连接。"""

    sessions: NativeSessions

    @contextlib.asynccontextmanager
    async def _thread(self, cid: str, sid: str) -> typing.AsyncIterator[tuple[AsyncAgentRuntimeClient, str]]:
        """按当前工作区和持久会话坐标定位线程，禁止把操作发给相邻会话。"""
        from agent_runtime import (
            AgentRuntimeError,
            AsyncAgentRuntimeClient,
        )

        runtime = self.sessions.runtime
        cwd = self.sessions.workspace()
        tid = ThreadBinding(runtime.home, cwd, cid, sid).resolve() if runtime.home.is_dir() and cid and sid else None
        if not tid:
            raise ValueError("当前会话还没有内核线程")
        connection = self.sessions.connections.get((cid, sid))
        try:
            async with asyncio.timeout(8):
                if connection is not None:
                    if connection.tid != tid:
                        raise RuntimeError("会话正在切换，请稍后重试")
                    yield connection.client, tid
                else:
                    config = runtime.configure(cwd, {}, None, operation="management")
                    async with AsyncAgentRuntimeClient(config) as client:
                        await client.initialize()
                        yield client, tid
        except (AgentRuntimeError, OSError, ValueError) as error:
            raise RuntimeError("内核未确认任务操作，请查询当前状态") from error

    async def goal(
        self, cid: str, sid: str, action: typing.Literal["get", "pause", "clear"],
    ) -> GoalSnapshot | None:
        """目标的启动必须经过根轮次和审批回调，菜单只能读、暂停和清除。"""
        from agent_runtime.generated.v2_all import (
            ThreadGoalClearResponse,
            ThreadGoalGetResponse,
            ThreadGoalSetResponse,
        )

        async with self._thread(cid, sid) as (client, tid):
            if action == "clear":
                await client.request(
                    "thread/goal/clear", {"threadId": tid, "origin": "user"}, response_model=ThreadGoalClearResponse,
                )
                return None
            if action == "pause":
                goal = (await client.request("thread/goal/set", {
                    "threadId": tid, "origin": "user", "status": "paused",
                }, response_model=ThreadGoalSetResponse)).goal
            else:
                goal = (await client.request(
                    "thread/goal/get", {"threadId": tid}, response_model=ThreadGoalGetResponse,
                )).goal
            if goal is None:
                return None
            if goal.thread_id != tid:
                raise RuntimeError("内核返回了其他线程的目标")
            return GoalSnapshot(goal.objective, goal.status.value, goal.tokens_used, goal.token_budget)

    async def queued(self, cid: str, sid: str) -> tuple[str, ...]:
        """分页读取内核队列，只返回文本摘要，不消费或重发已排队输入。"""
        from agent_runtime.generated.v2_all import (
            QueuedSubmission,
            TextUserInput,
        )

        class QueuePage(BaseModel):
            """约束实验接口的队列分页结果。"""

            data: list[QueuedSubmission]
            next_cursor: str | None = Field(alias="nextCursor")

        async with self._thread(cid, sid) as (client, tid):
            cursor = None
            seen: set[str] = set()
            rows = []
            while True:
                page = await client.request("thread/queue/list", {
                    "threadId": tid, "cursor": cursor, "limit": 32,
                }, response_model=QueuePage)
                for entry in page.data:
                    text = " ".join(item.root.text for item in entry.input if isinstance(item.root, TextUserInput))
                    rows.append(text[:200] or "[attachment]")
                cursor = page.next_cursor
                if not cursor:
                    return tuple(rows)
                if cursor in seen:
                    raise ValueError("内核返回重复队列游标")
                seen.add(cursor)

    async def timeline(self, cid: str, sid: str, limit: int) -> tuple[TimelineRecord, ...]:
        """只向前端投影最近的时间线位置、轮次和事件类型。"""
        async with self._thread(cid, sid) as (client, tid):
            result = await client.request("thread/timeline/list", {
                "threadId": tid, "limit": limit,
            }, response_model=_TimelinePage)
            rows = []
            for entry in result.data:
                if not entry.turn_id and entry.type != "realtime":
                    raise ValueError("时间线缺少轮次标识")
                rows.append(TimelineRecord(
                    entry.position, entry.item.type if entry.item and entry.type == "item" else entry.type,
                    entry.turn_id or "", entry.status or "",
                ))
            return tuple(rows)


async def run_goal(
    client: AsyncAgentRuntimeClient, tid: str, execution: TurnExecution,
    sink: NativeOutput, sessions: NativeSessions | None,
) -> RunResult:
    """以一次提交驱动多轮目标，逐轮记录进度，最后核对目标与轮次的共同终态。"""
    from agent_runtime import AgentRuntimeError
    from agent_runtime.generated.v2_all import (
        ThreadGoalClearedNotification,
        ThreadGoalGetResponse,
        ThreadGoalSetResponse,
        ThreadGoalUpdatedNotification,
        TurnStartedNotification,
    )

    goal = execution.goal
    if goal is None:
        raise ValueError("缺少目标")
    ctx = execution.context
    token = ("turn", tid, ctx.turn_id)
    params = {
        "threadId": tid, "origin": "user", "objective": goal.objective,
        "tokenBudget": goal.budget, "status": "active",
    }
    if client.receipts.turn(tid, ctx.turn_id) is None:
        old = await client.request("thread/goal/get", {"threadId": tid}, response_model=ThreadGoalGetResponse)
        if old.goal is not None:
            return RunResult(status="failed", error="已有目标，请先用 /goal 查看或 /goal clear 清除")
    route = client.register_goal_operation(tid)
    current = ""
    completed = None
    status = "active"
    pending = False
    active = (tid, client)
    try:
        prior = client.receipts.claim(token, params)
        if prior is not None:
            result = await sink.finish(await recorded_turn(client, client.receipts, tid, ctx.turn_id))
            if result.status == "interrupted" and prior.state != "active":
                return replace(result, reason=prior.state, error=f"目标已停止 · {prior.state}")
            return result
        pending = True
        started = await client.request("thread/goal/set", params, response_model=ThreadGoalSetResponse)
        if started.goal.thread_id != tid or started.goal.token_budget != goal.budget:
            raise RuntimeError("执行内核未确认目标预算")
        if sessions is not None:
            sessions.active_threads[ctx.sid] = active
        if sink.input_event:
            sink.input_event(MarkerEvent(type="turn.started", cid=ctx.cid, sid=ctx.sid, turn_id=ctx.turn_id))
        while True:
            if current:
                event = (await client.next_goal_notification(route)).payload
            else:
                async with asyncio.timeout(30):
                    event = (await client.next_goal_notification(route)).payload
            if isinstance(event, ThreadGoalUpdatedNotification):
                status = event.goal.status.value
            elif isinstance(event, ThreadGoalClearedNotification):
                status = "cleared"
            elif isinstance(event, TurnStartedNotification):
                current = event.turn.id
                client.receipts.record(token, "active", current, {"turnId": current})
                if completed is not None:
                    sink.segments.clear()
                    sink.buffered.clear()
                    sink.phases.clear()
                    sink.review_summary = None
                if sink.host:
                    sink.host.active_turn = (tid, current)
            elif current:
                result = await sink.consume(event, current)
                if result is not None:
                    completed = result
                    current = ""
                    if sink.host:
                        sink.host.active_turn = None
                    if not result.ok:
                        break
            if not current and status != "active" and completed is not None:
                break
        if completed is None:
            raise RuntimeError("内核目标尚无终态")
        pending = status == "active"
        client.receipts.record(token, status, completed.response_id, {"turnId": completed.response_id})
        if completed.ok and status != "complete":
            return replace(completed, status="interrupted", reason=status, error=f"目标已停止 · {status}")
        return completed
    finally:
        if sink.host:
            sink.host.active_turn = None
        if sessions is not None and sessions.active_threads.get(ctx.sid) is active:
            del sessions.active_threads[ctx.sid]
        try:
            if pending:
                with contextlib.suppress(AgentRuntimeError, OSError, ValueError):
                    async with asyncio.timeout(3):
                        await client.cancel_goal_operation(route)
                        # 取消请求只代表意图。等到内核同时确认目标和最后的物理轮次再解除门禁。
                        while route.turn_for_interrupt() and not route.is_finished():
                            await asyncio.sleep(0.05)
                        last = route.completed_turn
                        state = route.status.value if route.status is not None else "active"
                        if route.cleared:
                            state = "cleared"
                        if route.is_finished() and last is not None and state != "active":
                            client.receipts.record(token, state, last.id, {"turnId": last.id})
                            result = await sink.finish(last)
                            sink.submission_result = (
                                replace(result, status="interrupted", reason=state)
                                if result.ok and state != "complete" else result
                            )
        finally:
            client.unregister_goal_operation(route)
            route.finish()
            route.wake_notification_reader()


if __name__ == '__main__':
    pass
