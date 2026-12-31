# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import time
from collections.abc import (
    Awaitable,
    Callable,
)
from dataclasses import dataclass

from agent.domain.approvals import (
    ApprovalAction,
    ApprovalActionKind,
    ApprovalDecisionSource,
    ApprovalFact,
    ApprovalFactState,
    ApprovalResolutionReason,
    validate_decision,
)
from agent.ports.approval_core import (
    ApprovalFactStore,
    ApprovalPresentationPort,
)

__all__ = (
    "ApprovalCore",
    "RunApprovalRegistry",
)


@dataclass(slots=True)
class _RegisteredApproval:
    """保存一个身份对应的共享请求任务。"""

    action_kind: ApprovalActionKind
    action_fingerprint: str
    task: asyncio.Task[ApprovalFact]
    waiters: int = 0


@dataclass(frozen=True, slots=True)
class _ApprovalRegistryKey:
    """标识运行期应共享的同一审批等待任务。"""

    session_id: str
    run_id: str
    approval_id: str
    action_id: str


def _approval_registry_key(action: ApprovalAction) -> _ApprovalRegistryKey:
    """让同一 Run 内完全相同的 MCP 动作共享一个 pending 请求。"""
    identity = action.identity
    if action.kind is ApprovalActionKind.MCP:
        return _ApprovalRegistryKey(
            session_id=identity.session_id,
            run_id=identity.run_id,
            approval_id=f"mcp:{action.fingerprint.value}",
            action_id="shared",
        )
    return _ApprovalRegistryKey(
        session_id=identity.session_id,
        run_id=identity.run_id,
        approval_id=identity.approval_id,
        action_id=identity.action_id,
    )


class RunApprovalRegistry:
    """按完整 Session/Run 身份去重审批任务并隔离不同 Run。"""

    def __init__(self) -> None:
        """创建空的运行期审批注册表。"""
        self._entries: dict[_ApprovalRegistryKey, _RegisteredApproval] = {}
        self._lock = asyncio.Lock()

    async def run(
        self,
        action: ApprovalAction,
        operation: Callable[[], Awaitable[ApprovalFact]],
    ) -> ApprovalFact:
        """共享同一身份的进行中任务，并拒绝语义冲突。"""
        identity = action.identity
        registry_key = _approval_registry_key(action)
        async with self._lock:
            current = self._entries.get(registry_key)
            if current is not None:
                if (
                    current.action_kind is not action.kind
                    or current.action_fingerprint != action.fingerprint.value
                ):
                    raise ValueError("approval identity conflicts with active action")
                task = current.task
            else:
                task = asyncio.create_task(
                    operation(),
                    name=f"approval {identity.approval_id}",
                )
                current = _RegisteredApproval(
                    action_kind=action.kind,
                    action_fingerprint=action.fingerprint.value,
                    task=task,
                )
                self._entries[registry_key] = current
            current.waiters += 1

        try:
            return await asyncio.shield(task)
        finally:
            cancel_orphan = False
            async with self._lock:
                current = self._entries.get(registry_key)
                if current is not None and current.task is task:
                    current.waiters -= 1
                    if current.waiters == 0:
                        cancel_orphan = not task.done()
                        if cancel_orphan:
                            task.cancel()
                        del self._entries[registry_key]
            if cancel_orphan:
                await asyncio.gather(task, return_exceptions=True)

    async def close(self) -> None:
        """取消全部未完成审批任务并清空注册表。"""
        async with self._lock:
            tasks = tuple(entry.task for entry in self._entries.values())
            self._entries.clear()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


class ApprovalCore:
    """仅对同一请求去重并记录审批事实，后续授权由内核判定。"""

    def __init__(
        self,
        fact_store: ApprovalFactStore,
        *,
        registry: RunApprovalRegistry | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """绑定审批事实与运行期请求注册表。"""
        self._facts = fact_store
        self._registry = registry or RunApprovalRegistry()
        self._clock = clock

    async def request(self, action: ApprovalAction, presentation: ApprovalPresentationPort) -> ApprovalFact:
        """共享正在等待同一决定的请求，仅首个请求的展示载荷能够进入队列。"""
        return await self._registry.run(action, lambda: self._request_once(action, presentation))

    async def close(self) -> None:
        """关闭运行期审批任务。"""
        await self._registry.close()

    async def _request_once(self, action: ApprovalAction, presentation: ApprovalPresentationPort) -> ApprovalFact:
        """原子登记并核对已有动作，终态只按原请求身份回放。"""
        current = await self._facts.record_requested(action)
        if current.action_kind is not action.kind or current.action_fingerprint != action.fingerprint:
            raise ValueError("approval identity conflicts with persisted action")
        if current.state is not ApprovalFactState.REQUESTED:
            return current

        try:
            decision, source, reason = await presentation.present(action)
        except asyncio.CancelledError:
            return await self._facts.abandon(
                current.identity,
                source=ApprovalDecisionSource.POLICY,
                reason=ApprovalResolutionReason.CLOSED,
                resolved_at=self._clock(),
            )
        validate_decision(action, decision)
        return await self._facts.resolve(
            current.identity,
            decision,
            source=source,
            reason=reason,
            resolved_at=self._clock(),
        )


if __name__ == '__main__':
    pass
