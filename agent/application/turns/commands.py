# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing
from dataclasses import dataclass

from agent.domain import RecoveryAction
from agent.ports.conversation import LocalSessionsPort
from agent.ports import (
    RecoveryResolution,
    RunFact,
    RunPersistence,
    RunSnapshot,
    RunRecoveryResolutionRecord,
    SessionRuntimeFactory,
    TurnExecutor,
    TurnExecutorResult,
    remote_turn_binding,
)
from agent.protocol import (
    RemoteStreamRequest,
    RunCommand,
    RunEvent,
    SubmitReviewCommand,
)
from agent.protocol.json_value import (
    ThawedJsonValue,
)
from .projections import (
    RunResultProjection,
    project_run_result,
)

ResultValue = typing.TypeVar("ResultValue", bound=TurnExecutorResult)


@dataclass(frozen=True, slots=True)
class SubmitTurnResult(typing.Generic[ResultValue]):
    """返回主动 Turn 的原始结果和本地事件投影。"""

    value: ResultValue
    events: tuple[RunEvent, ...]
    projection: RunResultProjection


@dataclass(frozen=True, slots=True)
class SessionRecoveryResult:
    """描述一次 Session 恢复探测后仍待处理和可恢复编辑的命令。"""

    pending: tuple[RunSnapshot, ...]
    restore_commands: tuple[RunCommand, ...]
    resolved_run_ids: tuple[str, ...]
    redispatch_reviews: tuple[SubmitReviewCommand, ...] = ()


class TurnApplication(typing.Generic[ResultValue]):
    """编排主动 Turn 提交、事件投影和 Session 生命周期操作。"""

    def __init__(
        self,
        persistence: RunPersistence | None = None,
        *,
        runtime_factory: SessionRuntimeFactory[ResultValue] | None = None,
    ) -> None:
        """创建由注入 runtime 持有 Session 可变状态的应用入口。"""
        self._persistence = persistence
        if not callable(runtime_factory):
            raise TypeError("session runtime factory must be callable")
        self._runtime = runtime_factory(persistence)

    @property
    def closed(self) -> bool:
        """返回底层 Session runtime 是否已经完成关闭。"""
        return self._runtime.closed

    async def submit(
        self,
        command: RunCommand,
        executor: TurnExecutor[ResultValue],
    ) -> SubmitTurnResult[ResultValue]:
        """提交命令并从该 Run 的完整事件序列生成稳定结果投影。"""
        try:
            execution = await self._runtime.execute(command, executor)
        except asyncio.CancelledError:
            await self._runtime.cancel_session(command.session_id)
            raise
        return SubmitTurnResult(
            value=execution.value,
            events=execution.events,
            projection=project_run_result(execution.events),
        )

    async def cancel_session(self, session_id: str) -> None:
        """取消指定 Session 的活动 Run 和排队命令，并等待清理完成。"""
        await self._runtime.cancel_session(session_id)

    async def close_session(self, session_id: str) -> None:
        """关闭指定 Session，并等待已接收命令自然收束。"""
        await self._runtime.close_session(session_id)

    async def retire_session(self, session_id: str) -> None:
        """关闭并封锁指定 Session，防止旧身份在同一进程复活。"""
        await self._runtime.retire_session(session_id)

    async def recover_session(
        self,
        session_id: str,
    ) -> tuple[RunSnapshot, ...]:
        """读取未终结 Run 及其安全恢复动作，不自动调用执行端口。"""
        return await self._runtime.recover_session(session_id)

    async def resolve_recovery(
        self,
        run_id: str,
        *,
        request_id: str,
        resolution: RecoveryResolution,
        result_payload: typing.Mapping[str, ThawedJsonValue] | None = None,
        error: str = "",
    ) -> RunRecoveryResolutionRecord:
        """保存外部权威恢复决议，并解除对应 Run 的本地恢复门禁。"""
        if self._persistence is None:
            raise RuntimeError("run persistence is unavailable")
        return await self._persistence.resolve_recovery(
            run_id,
            request_id=request_id,
            resolution=resolution,
            result_payload=result_payload,
            error=error,
        )

    async def record_remote_request(
        self,
        command: RunCommand,
        request: RemoteStreamRequest,
    ) -> None:
        """在远端提交前持久化当前 Run 的完整冻结请求。"""
        if self._persistence is None:
            raise RuntimeError("run persistence is unavailable")
        await self._persistence.save_remote_request(command, request)

    async def reconcile_local_session(
        self, session_id: str, sessions: LocalSessionsPort,
    ) -> SessionRecoveryResult:
        """按本地转录和回执核验异常退出的轮次，未确认的操作不重发。"""
        snapshots = await self.recover_session(session_id)
        if not snapshots or self._persistence is None:
            return SessionRecoveryResult(snapshots, (), ())
        restored: list[RunCommand] = []
        queued_reviews: list[SubmitReviewCommand] = []
        resolved: list[str] = []
        for snapshot in snapshots:
            command = snapshot.command
            if snapshot.recovery_action is RecoveryAction.REDISPATCH:
                if isinstance(command, SubmitReviewCommand):
                    queued_reviews.append(command)
                    continue
                await self.resolve_recovery(
                    command.run_id, request_id=f"local_queued_{command.run_id}",
                    resolution="not_executed", error="未提交到本地执行内核",
                )
                restored.append(command)
            else:
                binding = remote_turn_binding(command)
                if binding is None:
                    await self.resolve_recovery(
                        command.run_id, request_id=f"local_unbound_{command.run_id}",
                        resolution="failed", error="历史任务缺少会话坐标，已停止且不会重放",
                    )
                    resolved.append(command.run_id)
                    continue
                status = await sessions.status(binding.cid, binding.sid, binding.turn_id)
                if status not in ("completed", "failed", "interrupted", "cancelled"):
                    continue
                await self.resolve_recovery(
                    command.run_id, request_id=f"local_resolved_{command.run_id}",
                    resolution="committed" if status == "completed" else "failed",
                    result_payload={"status": status, "turn_id": binding.turn_id},
                    error="" if status == "completed" else status,
                )
            resolved.append(command.run_id)
        return SessionRecoveryResult(await self.recover_session(session_id), tuple(restored), tuple(resolved), tuple(queued_reviews))

    async def events(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
    ) -> tuple[RunEvent, ...]:
        """按本地事件游标读取已经持久提交的 Run 事件。"""
        if self._persistence is None:
            return ()
        return await self._persistence.load_events(
            run_id,
            after_sequence=after_sequence,
        )

    async def facts(
        self,
        run_id: str,
        *,
        kind: str | None = None,
    ) -> tuple[RunFact, ...]:
        """读取最终消息、工具结果、审批决定和证据引用。"""
        if self._persistence is None:
            return ()
        return await self._persistence.load_facts(run_id, kind=kind)

    async def close(self, *, cancel_running: bool = False) -> None:
        """关闭 application 管理的全部 Session。"""
        await self._runtime.close(cancel_running=cancel_running)


async def submit_turn(
    command: RunCommand,
    executor: TurnExecutor[ResultValue],
    *,
    runtime_factory: SessionRuntimeFactory[ResultValue],
) -> SubmitTurnResult[ResultValue]:
    """在注入的短生命周期 Session runtime 中执行一个主动 Turn 命令。"""
    application = TurnApplication(
        runtime_factory=runtime_factory,
    )
    try:
        return await application.submit(command, executor)
    finally:
        await application.close()


if __name__ == '__main__':
    pass
