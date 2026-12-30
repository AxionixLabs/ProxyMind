# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import os
import typing

from pathlib import Path

from agent.ports.process_tools import ProcessSessionSnapshot
from infrastructure.platform.process_sessions import ProcessSessionManager


class WorkspaceCoding:
    """管理绑定当前工作区的进程快照。"""

    def __init__(
        self,
        root: str | os.PathLike[str] | None = None,
        *,
        process_sessions: ProcessSessionManager,
    ) -> None:
        """初始化共享运行时状态并装配各能力组件。"""
        self.root = Path(root or os.getcwd()).resolve()

        if not isinstance(process_sessions, ProcessSessionManager):
            raise TypeError("process_sessions must be ProcessSessionManager")
        self._process_sessions = process_sessions

    async def running_exec_sessions(self) -> dict[str, typing.Any]:
        """返回当前仍在运行的本地进程会话摘要。"""
        snapshot = await self._process_sessions.running_snapshot()
        snapshot["revision"] = self._process_sessions.change_revision
        return snapshot

    async def exec_session_snapshots(self) -> tuple[ProcessSessionSnapshot, ...]:
        """返回不消费工具输出的进程调用生命周期快照。"""
        return await self._process_sessions.execution_snapshots()

    async def wait_exec_sessions_update(
        self,
        *,
        revision: int,
        timeout_sec: float,
    ) -> dict[str, typing.Any]:
        """等待任意本地进程会话变更。"""
        return await self._process_sessions.wait_for_change(
            revision=revision,
            timeout_sec=timeout_sec,
        )

    async def stop_exec_sessions(
        self,
        *,
        session_ids: typing.Iterable[str] | None = None,
    ) -> dict[str, typing.Any]:
        """停止指定或全部仍在运行的本地进程会话。"""
        return await self._process_sessions.stop_running_sessions(
            session_ids=session_ids,
        )

    async def mark_exec_session_background(self, session_id: str) -> bool:
        """把指定本地进程会话移入后台终端集合。"""
        return await self._process_sessions.mark_background(session_id)

    async def wait_exec_session_update(
        self,
        session_id: str,
        *,
        revision: int,
        timeout_sec: float
    ) -> dict[str, typing.Any]:
        """等待本地进程会话事件并返回事件携带的最新快照。"""
        changed = await self._process_sessions.wait_for_update(
            session_id,
            revision=revision,
            timeout_sec=timeout_sec,
        )
        if not changed:
            return {"changed": False}

        delta = await self._process_sessions.output_delta(
            session_id,
            revision=revision,
        )

        snapshot = delta.get("snapshot")
        if not isinstance(snapshot, dict):
            return {
                "changed": True,
                "event": "failed",
                "delta": delta.get("items", []),
                "delta_reset": bool(delta.get("reset")),
                "snapshot": {
                    "ok": False,
                    "reason": "exec_session_update_unavailable",
                    "session_id": str(session_id or "").strip(),
                },
            }
        if str(snapshot.get("status") or "").strip() == "exited":
            snapshot = await self._process_sessions.output_snapshot(
                session_id,
                max_output_chars=120000,
            )

        return {
            "changed": True,
            "event": (
                "completed"
                if str(snapshot.get("status") or "").strip() == "exited"
                else "delta"
            ),
            "delta": delta.get("items", []),
            "delta_reset": bool(delta.get("reset")),
            "snapshot": snapshot,
        }

    async def exec_session_output_snapshot(
        self,
        *,
        session_id: str,
        max_output_chars: int = 12000
    ) -> dict[str, typing.Any]:
        """返回 exec_command 会话的只读输出快照。"""
        return await self._process_sessions.output_snapshot(
            session_id,
            max_output_chars=max_output_chars,
        )

    async def control_exec_session(
        self,
        *,
        session_id: str,
        control: str,
    ) -> dict[str, typing.Any]:
        """对本地进程会话执行显式控制动作。"""
        session = self._process_sessions.get(session_id)
        if session is None:
            return {
                "ok": False,
                "reason": "exec_session_not_found",
                "session_id": str(session_id or "").strip(),
            }

        reason = await self._process_sessions.apply(session, control=control)

        if reason is not None:
            return {
                "ok": False,
                "reason": reason,
                "session_id": session.session_id
            }

        return await self._process_sessions.output_snapshot(
            session.session_id,
            max_output_chars=12000,
        )

    async def close(self) -> None:
        """关闭全部本地进程会话。"""
        await self._process_sessions.close()


if __name__ == '__main__':
    pass
