# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import typing
from collections.abc import Mapping
from dataclasses import (
    dataclass,
    replace,
)

from agent.adapters.protocol.native_history import (
    final_reply_item,
    load_turn_items,
    recent_turns,
)
from agent.adapters.protocol.native_sessions import NativeSessions
from agent.application.agents.views import AgentSnapshot

if typing.TYPE_CHECKING:
    from agent_runtime import AsyncAgentRuntimeClient
    from agent_runtime.generated.v2_all import Turn


async def verified_child_reply(
    source_thread: tuple[str, AsyncAgentRuntimeClient] | None,
    target: str,
    agent_turn_id: str | None,
) -> str:
    """核对直属子线程与完成事件指定的子轮次，只读取该轮次的回复。"""
    from agent_runtime import AgentRuntimeError

    if source_thread is None or not agent_turn_id:
        return ""
    parent, client = source_thread
    if not target or parent == target:
        return ""
    for attempt in range(2):
        try:
            async with asyncio.timeout(1):
                thread = (await client.thread_read(target, include_turns=False)).thread
                if thread.id != target or thread.parent_thread_id != parent:
                    return ""
                async for turn in recent_turns(client, target):
                    if turn.id != agent_turn_id:
                        continue
                    if turn.status.value != "completed":
                        return ""
                    reply = final_reply_item(await load_turn_items(client, target, turn))
                    return reply[1] if reply else ""
        except ValueError:
            return ""
        except (AgentRuntimeError, OSError, TimeoutError):
            if attempt:
                return ""
        if not attempt:
            await asyncio.sleep(0.05)
    return ""


@dataclass(frozen=True, slots=True)
class NativeAgents:
    """从当前会话的内核事件投影子线程，控制请求仅借用活动轮次的连接。"""

    sessions: NativeSessions

    async def snapshots(self, root_session_id: str) -> tuple[AgentSnapshot, ...]:
        """按内核线程身份合并状态，不从扩展工具的任意返回值推导控制权限。"""
        if not root_session_id:
            return ()
        items: dict[str, AgentSnapshot] = {}
        active = root_session_id in self.sessions.active_threads
        for entry in self.sessions.history.read_transcript(root_session_id):
            if entry.event not in ("tool.completed", "tool.failed"):
                continue
            if entry.payload.get("name") not in {
                "spawn_agent", "agent_interaction", "interrupt_agent", "agent_completed",
                "wait_agent", "send_input", "resume_agent", "close_agent",
                "send_message", "followup_task", "list_agents",
            }:
                continue
            result = entry.payload.get("result")
            data = result.get("data") if isinstance(result, Mapping) else None
            agents = data.get("agents") if isinstance(data, Mapping) else None
            if not isinstance(agents, Mapping):
                continue
            for tid, state in agents.items():
                if not isinstance(tid, str) or not tid or not isinstance(state, Mapping):
                    continue
                previous = items.get(tid)
                status = state.get("status")
                if not isinstance(status, str):
                    continue
                if status == "interacted":
                    status = previous.status if previous else "unknown"
                message = state.get("message")
                activity = previous.activity if previous else ()
                if isinstance(message, str) and message:
                    activity = (message,)
                path = state.get("path")
                if not isinstance(path, str) or not path:
                    path = previous.task_path if previous else tid
                items[tid] = AgentSnapshot(
                    agent_id=tid, task_path=path,
                    status="unknown" if not active and status in ("pending", "running") else status,
                    activity=activity,
                    interruptible=active and status in ("pending", "running"),
                )
        paths = {item.task_path: tid for tid, item in items.items()}
        snapshots = []
        for item in items.values():
            parent_path = item.task_path.rpartition("/")[0]
            snapshots.append(replace(
                item, parent_agent_id=paths.get(parent_path),
                interruptible=item.interruptible and parent_path in ("", "/root"),
            ))
        return tuple(snapshots)

    async def _read(self, sid: str, target: str, *, detail: bool = False) -> tuple[Turn, ...]:
        """向内核核对线程及直接父级，拒绝跨会话控制。"""
        from agent_runtime import AgentRuntimeError

        active = self.sessions.active_threads.get(sid)
        if active is None:
            raise ValueError("当前会话已结束")
        parent, client = active
        if parent == target:
            raise ValueError("不能通过子线程菜单操作主线程")
        try:
            thread = (await client.thread_read(target, include_turns=False)).thread
            if thread.id != target or thread.parent_thread_id != parent:
                raise ValueError("子线程不属于当前主线程")
            recent = []
            async for turn in recent_turns(client, target, limit=2 if detail else 1, full=detail):
                recent.append(turn)
                if len(recent) >= (2 if detail else 1):
                    break
            return tuple(reversed(recent))
        except (AgentRuntimeError, OSError, TimeoutError) as error:
            raise RuntimeError("无法读取子线程状态") from error

    async def get(self, root_session_id: str, target: str) -> AgentSnapshot:
        """显示最近的内核结果，活动线程另读取命令和回复。"""
        snapshots = await self.snapshots(root_session_id)
        snapshot = next((item for item in snapshots if item.agent_id == target), None)
        if snapshot is None:
            raise ValueError("未找到该子线程")
        if root_session_id not in self.sessions.active_threads or snapshot.parent_agent_id:
            return snapshot
        from agent_runtime.generated.v2_all import (
            AgentMessageThreadItem,
            CommandExecutionThreadItem,
        )

        turns = await self._read(root_session_id, target, detail=True)
        recent = []
        for turn in turns:
            for item in turn.items:
                if isinstance(item.root, AgentMessageThreadItem):
                    recent.append(item.root.text)
                elif isinstance(item.root, CommandExecutionThreadItem):
                    recent.append(f"$ {item.root.command}")
        return replace(snapshot, activity=tuple(recent[-2:]) or snapshot.activity)

    async def interrupt(self, root_session_id: str, target: str) -> None:
        """只中断当前连接核实过的活动子轮次，终态以随后的内核事件为准。"""
        from agent_runtime import AgentRuntimeError

        active = self.sessions.active_threads.get(root_session_id)
        if active is None:
            raise ValueError("没有可中断的轮次")
        turns = await self._read(root_session_id, target)
        if not turns or turns[-1].status.value != "inProgress":
            raise ValueError("该子线程当前未执行任务")
        if self.sessions.active_threads.get(root_session_id) is not active:
            raise ValueError("当前轮次已切换")
        try:
            await active[1].turn_interrupt(target, turns[-1].id)
        except (AgentRuntimeError, OSError, TimeoutError) as error:
            raise RuntimeError("内核未确认中断请求") from error


if __name__ == '__main__':
    pass
