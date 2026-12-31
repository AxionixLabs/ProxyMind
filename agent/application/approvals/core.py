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
    ApprovalDecision,
    ApprovalDecisionKind,
    ApprovalDecisionSource,
    ApprovalFact,
    ApprovalFactState,
    ApprovalResolutionReason,
    SessionGrant,
    approval_grant_key,
    validate_decision,
)
from agent.ports.approval_core import (
    ApprovalFactStore,
    ApprovalPresentationPort,
    SessionGrantStore,
)

__all__ = (
    "ApprovalCore",
    "PresentationArbiter",
    "RunApprovalRegistry",
)


class PresentationArbiter:
    """串行化审批展示，展示锁与事实决定等待相互独立。"""

    def __init__(self, presentation: ApprovalPresentationPort) -> None:
        """绑定只负责 UI 或交互的展示端口。"""
        self._presentation = presentation
        self._lock = asyncio.Lock()

    async def present(self, action: ApprovalAction) -> ApprovalDecision:
        """按 FIFO 锁顺序展示一项动作并等待决定。"""
        async with self._lock:
            decision = await self._presentation.present(action)
        validate_decision(action, decision)
        return decision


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
    """协调审批展示、决定去重、事实存储和宿主会话授权。"""

    def __init__(
        self,
        fact_store: ApprovalFactStore,
        grant_store: SessionGrantStore,
        *,
        presentation: ApprovalPresentationPort | None = None,
        registry: RunApprovalRegistry | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """绑定审批事实、授权和交互端口。"""
        self._facts = fact_store
        self._grants = grant_store
        self._presentation = presentation
        self._registry = registry or RunApprovalRegistry()
        self._clock = clock

    async def request(self, action: ApprovalAction, *, kernel_approval: bool = False) -> ApprovalFact:
        """按请求身份去重，内核回调不读写宿主的可复用授权。"""
        return await self._registry.run(
            action,
            lambda: self._request_once(action, kernel_approval=kernel_approval),
        )

    async def close(self) -> None:
        """关闭运行期审批任务。"""
        await self._registry.close()

    async def _request_once(self, action: ApprovalAction, *, kernel_approval: bool) -> ApprovalFact:
        """处理一次已经按身份去重的审批请求。"""
        current = await self._facts.find(action.identity)
        if current is not None:
            if (
                current.action_kind is not action.kind
                or current.action_fingerprint != action.fingerprint
            ):
                raise ValueError("approval identity conflicts with persisted action")
            if current.state is not ApprovalFactState.REQUESTED:
                return current

        current = await self._facts.record_requested(action)
        if current.state is not ApprovalFactState.REQUESTED:
            return current

        grant = None if kernel_approval else await self._grants.find(approval_grant_key(action))
        if grant is not None:
            return await self._resolve(
                action,
                current,
                ApprovalDecision(
                    kind=ApprovalDecisionKind.ALLOW_FOR_SESSION,
                    action_fingerprint=action.fingerprint,
                ),
                source=ApprovalDecisionSource.POLICY,
                reason=ApprovalResolutionReason.POLICY,
            )

        presentation = self._presentation
        if presentation is None:
            return await self._facts.resolve(
                current.identity,
                ApprovalDecision(
                    kind=ApprovalDecisionKind.UNAVAILABLE,
                    action_fingerprint=action.fingerprint,
                ),
                source=ApprovalDecisionSource.POLICY,
                reason=ApprovalResolutionReason.UNAVAILABLE,
                resolved_at=self._clock(),
            )

        try:
            decision = await presentation.present(action)
        except asyncio.CancelledError:
            return await self._facts.abandon(
                current.identity,
                source=ApprovalDecisionSource.POLICY,
                reason=ApprovalResolutionReason.CLOSED,
                resolved_at=self._clock(),
            )
        return await self._resolve(
            action,
            current,
            decision,
            source=ApprovalDecisionSource.USER,
            reason=ApprovalResolutionReason.USER,
            kernel_approval=kernel_approval,
        )

    async def _resolve(
        self,
        action: ApprovalAction,
        current: ApprovalFact,
        decision: ApprovalDecision,
        *,
        source: ApprovalDecisionSource,
        reason: ApprovalResolutionReason,
        kernel_approval: bool = False,
    ) -> ApprovalFact:
        """校验并提交决定，成功的 Session grant 才进入 grant store。"""
        validate_decision(action, decision)
        resolved = await self._facts.resolve(
            current.identity,
            decision,
            source=source,
            reason=reason,
            resolved_at=self._clock(),
        )
        remember_for_session = (
            decision.kind is ApprovalDecisionKind.ALLOW_FOR_SESSION
            or (
                action.kind is ApprovalActionKind.MCP
                and decision.kind is ApprovalDecisionKind.APPLY_AMENDMENT
            )
        )
        if remember_for_session and not kernel_approval:
            grant_decision = ApprovalDecision(
                kind=ApprovalDecisionKind.ALLOW_FOR_SESSION,
                action_fingerprint=action.fingerprint,
            )
            await self._grants.remember(
                SessionGrant(
                    key=approval_grant_key(action),
                    decision=grant_decision,
                    granted_at=self._clock(),
                )
            )
        return resolved


if __name__ == '__main__':
    pass
