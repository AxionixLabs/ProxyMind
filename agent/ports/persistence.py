# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Mapping
from dataclasses import dataclass

from agent.domain import (
    RecoveryAction,
    RunStatus,
)
from agent.protocol import (
    RunCommand,
    RunEvent,
)
from agent.protocol.json_value import ThawedJsonValue


@dataclass(frozen=True, slots=True)
class RunSnapshot:
    """描述可脱离具体数据库实现读取的 Run 恢复快照。"""

    command: RunCommand
    status: RunStatus
    sequence: int
    snapshot_version: int
    effect_id: str
    effect_status: str
    recovery_action: RecoveryAction | None
    updated_at: str


@dataclass(frozen=True, slots=True)
class RunRecoveryDetail:
    """描述一项阻止新 Run 派发的恢复快照摘要。"""

    run_id: str
    session_id: str
    status: str
    sequence: int
    effect_id: str
    effect_status: str
    action: str
    updated_at: str


RecoveryResolution: typing.TypeAlias = typing.Literal[
    "committed",
    "failed",
    "not_executed",
]


@dataclass(frozen=True, slots=True)
class RunRecoveryResolutionRecord:
    """描述一项已经由权威来源确认的 Run 恢复决议。"""

    run_id: str
    request_id: str
    resolution: RecoveryResolution
    result_payload: Mapping[str, ThawedJsonValue] | None
    error: str
    resolved_at: str


class RunPersistenceConflict(ValueError):
    """表示持久化身份或事件序列与已有 Run 事实冲突。"""


class RunRecoveryRequired(RuntimeError):
    """表示 Session 存在必须显式恢复或核对的未终结 Run。"""

    def __init__(self, snapshots: tuple[RunSnapshot, ...]) -> None:
        """保存阻止新派发的权威恢复快照。"""
        self.snapshots = snapshots
        self.details = tuple(
            RunRecoveryDetail(
                run_id=item.command.run_id,
                session_id=item.command.session_id,
                status=item.status.value,
                sequence=item.sequence,
                effect_id=item.effect_id,
                effect_status=item.effect_status,
                action=(
                    item.recovery_action.value
                    if item.recovery_action is not None
                    else ""
                ),
                updated_at=item.updated_at,
            )
            for item in snapshots
        )
        actions = ", ".join(
            f"{item.command.run_id}:{item.recovery_action.value}"
            for item in snapshots
            if item.recovery_action is not None
        )
        super().__init__(f"session recovery is required: {actions}")


class RunPersistence(typing.Protocol):
    """持久化 Run 事件、快照与 outbox，并提供重启恢复读取。"""

    async def append_event(
        self,
        command: RunCommand,
        event: RunEvent,
    ) -> None:
        """在同一事务中追加事件并推进快照与 outbox。"""
        ...

    async def find_run(
        self,
        command: RunCommand,
    ) -> RunSnapshot | None:
        """按 Run 或幂等身份读取并校验已有快照。"""
        ...

    async def recover_session(
        self,
        session_id: str,
    ) -> tuple[RunSnapshot, ...]:
        """读取 Session 中全部未终结 Run 及其恢复动作。"""
        ...

    async def resolve_recovery(
        self,
        run_id: str,
        *,
        request_id: str,
        resolution: RecoveryResolution,
        result_payload: Mapping[str, ThawedJsonValue] | None = None,
        error: str = "",
    ) -> RunRecoveryResolutionRecord:
        """幂等记录权威恢复决议并解除对应 Run 的恢复门禁。"""
        ...

    async def load_events(
        self,
        run_id: str,
        *,
        after_sequence: int = 0,
    ) -> tuple[RunEvent, ...]:
        """从指定本地事件游标之后读取 Run 事实。"""
        ...


if __name__ == '__main__':
    pass
