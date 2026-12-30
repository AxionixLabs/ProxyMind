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
from agent.adapters.protocol.native_queries import (
    query_pages,
    read_goal,
)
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
            if connection is not None:
                if connection.tid != tid:
                    raise RuntimeError("会话正在切换，请稍后重试")
                async with asyncio.timeout(8):
                    yield connection.client, tid
            else:
                config = await runtime.configure(cwd, {}, None, operation="management")
                async with asyncio.timeout(8), AsyncAgentRuntimeClient(config) as client:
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
                goal = await read_goal(client, tid)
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
            rows = []
            async for page in query_pages(
                lambda cursor: client.request("thread/queue/list", {
                    "threadId": tid, "cursor": cursor, "limit": 32,
                }, response_model=QueuePage),
                repeated=ValueError("内核返回重复队列游标"),
            ):
                for entry in page.data:
                    text = " ".join(item.root.text for item in entry.input if isinstance(item.root, TextUserInput))
                    rows.append(text[:200] or "[attachment]")
            return tuple(rows)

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


def _goal_result(result: RunResult, state: str) -> RunResult:
    """将已确认的目标停止原因用于实时、取消和回放结果，保留内核报告的错误。"""
    if state in {"active", "complete"} or result.status not in {"completed", "interrupted"}:
        return result
    return replace(result, status="interrupted", reason=state, error=result.error or f"目标已停止 · {state}")


async def run_user_shell(
    client: AsyncAgentRuntimeClient, tid: str, execution: TurnExecution, sink: NativeOutput,
) -> RunResult:
    """只提交用户在交互终端显式输入的命令，沿用内核事件与去重回执。"""
    from agent_runtime import AgentRuntimeError
    from agent_runtime.generated.v2_all import (
        ThreadShellCommandResponse,
        TurnStartedNotification,
    )

    ctx = execution.context
    command = execution.message.removeprefix("!").strip()
    if ctx.source != "tui" or not execution.message.startswith("!") or not command or execution.goal is not None:
        raise ValueError("仅交互终端允许显式运行用户命令")
    token = ("turn", tid, ctx.turn_id)
    params = {"threadId": tid, "command": command}
    # 此 RPC 只确认接收，不返回轮次 ID。先订阅 SDK 的线程事件队列，避免快速命令先于回执完成。
    route = client.register_goal_operation(tid)
    current = ""
    try:
        if client.receipts.claim(token, params) is not None:
            return await sink.finish(await recorded_turn(client, client.receipts, tid, ctx.turn_id))
        await client.request("thread/shellCommand", params, response_model=ThreadShellCommandResponse)
        async with asyncio.timeout(30):
            while not current:
                event = (await client.next_goal_notification(route)).payload
                if isinstance(event, TurnStartedNotification) and event.thread_id == tid:
                    current = event.turn.id
        client.receipts.record(token, "accepted", current, {"turnId": current})
        if sink.input_event:
            sink.input_event(MarkerEvent(type="turn.started", cid=ctx.cid, sid=ctx.sid, turn_id=ctx.turn_id))
        while True:
            event = (await client.next_goal_notification(route)).payload
            result = await sink.consume(event, current)
            if result is not None:
                client.receipts.record(token, "complete", current, {"turnId": current})
                return result
    except asyncio.CancelledError:
        active = current or route.current_turn()
        if active:
            with contextlib.suppress(AgentRuntimeError, OSError, ValueError):
                async with asyncio.timeout(3):
                    await client.turn_interrupt(tid, active)
        raise
    finally:
        client.unregister_goal_operation(route)
        route.finish()
        route.wake_notification_reader()


async def run_goal(
    client: AsyncAgentRuntimeClient, tid: str, execution: TurnExecution,
    sink: NativeOutput, sessions: NativeSessions | None,
) -> RunResult:
    """以一次提交驱动多轮目标，逐轮记录进度，最后核对目标与轮次的共同终态。"""
    from agent_runtime import AgentRuntimeError
    from agent_runtime.generated.v2_all import (
        ThreadGoalClearedNotification,
        ThreadGoalSetResponse,
        ThreadGoalUpdatedNotification,
        TurnStartedNotification,
    )

    goal = execution.goal
    if goal is None:
        raise ValueError("缺少目标")
    ctx = execution.context
    token = ("turn", tid, ctx.turn_id)
    # SDK 的 start_goal_operation 会先清除旧目标，且不能传入用户授权来源和令牌预算。
    params = {
        "threadId": tid, "origin": "user", "objective": goal.objective,
        "tokenBudget": goal.budget, "status": "active",
    }
    if client.receipts.turn(tid, ctx.turn_id) is None:
        if await read_goal(client, tid) is not None:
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
            return _goal_result(result, prior.state)
        pending = True
        started = await client.request("thread/goal/set", params, response_model=ThreadGoalSetResponse)
        if started.goal.thread_id != tid or started.goal.token_budget != goal.budget:
            raise RuntimeError("执行内核未确认目标预算")
        if sessions is not None:
            sessions.active_threads[ctx.sid] = active
        if sink.input_event:
            sink.input_event(MarkerEvent(type="turn.started", cid=ctx.cid, sid=ctx.sid, turn_id=ctx.turn_id))
        # SDK 可能已预读后续轮次，按事件队列的顺序绑定审批和回执。
        while True:
            async with asyncio.timeout(None if current else 30):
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
                if result is None:
                    continue
                completed = result
                current = ""
                if sink.host:
                    sink.host.active_turn = None
            if current or completed is None or (completed.ok and status == "active"):
                continue
            pending = status == "active"
            client.receipts.record(token, status, completed.response_id, {"turnId": completed.response_id})
            return _goal_result(completed, status)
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
                            sink.submission_result = _goal_result(await sink.finish(last), state)
        finally:
            client.unregister_goal_operation(route)
            route.finish()
            route.wake_notification_reader()


if __name__ == '__main__':
    pass
