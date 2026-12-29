# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
from dataclasses import dataclass
from functools import partial

from agent.ports.desktop import (
    ActivateDesktopWindow,
    DesktopActivity,
    DesktopCommand,
    DesktopError,
    DesktopInput,
    DesktopResult,
    DesktopScope,
    DesktopSessionFactory,
    DesktopSessionPort,
    ListDesktopWindows,
    ObserveDesktopWindow,
    ValidateDesktopObservation,
)


@dataclass(slots=True)
class _DesktopEntry:
    """保存单个 Harness 会话的原生资源与关闭进度。"""

    scope: DesktopScope | None = None
    session: DesktopSessionPort | None = None
    activity: DesktopActivity | None = None
    ending: asyncio.Task[bool] | None = None
    active: asyncio.Task[DesktopResult] | None = None
    closing: asyncio.Task[None] | None = None
    closed: bool = False


class DesktopRuntime:
    """持有进程内各会话的桌面资源，用同一 FIFO 锁串行执行桌面操作。

    组合根创建一个实例并注入原生工厂。根会话、子代理和后台会话按 sid 隔离引用；
    原生会话另持有操作级跨进程输入锁，不在模型思考或审批等待时占用桌面。
    """

    def __init__(self, factory: DesktopSessionFactory) -> None:
        """绑定工厂但不探测平台、不启动原生进程。"""
        self._factory = factory
        self._entries: dict[str, _DesktopEntry] = {}
        self._operation_lock = asyncio.Lock()
        self._closed = False
        self._closing: asyncio.Task[None] | None = None

    async def execute(self, scope: DesktopScope, command: DesktopCommand) -> DesktopResult:
        """在冻结范围内执行一次桌面操作，失败和取消均不重放。"""
        if not scope.session_id.strip() or not scope.cwd.strip():
            raise ValueError("Desktop session and workspace are required")
        if self._closed:
            raise DesktopError("unavailable", "Desktop runtime is closed")
        scope.activity.require_open()
        entry = self._entries.get(scope.session_id)
        if entry is None:
            if len(self._entries) >= 128:
                raise DesktopError("session_limit", "Too many desktop sessions")
            entry = _DesktopEntry()
            self._entries[scope.session_id] = entry
        async with self._operation_lock:
            if self._closed or entry.closed:
                raise DesktopError("unavailable", "Desktop session was closed while queued")
            scope.activity.require_open()
            if entry.activity is not None and entry.activity is not scope.activity:
                raise DesktopError("desktop_busy", "Another turn owns this desktop session")
            active = asyncio.create_task(self._execute(entry, scope, command))
            entry.active = active
            try:
                return await active
            except DesktopError as error:
                if error.code in {"user_interrupted", "input_stopped"}:
                    scope.activity.stopped = True
                if error.code in {"timeout", "protocol_error", "transport_closed", "unavailable",
                                   "overlay_unavailable", "input_monitor_unavailable"}:
                    scope.activity.stopped = True
                    await self.close_session(scope.session_id)
                raise
            except BaseException:
                await self.close_session(scope.session_id)
                raise
            finally:
                entry.active = None

    async def _execute(self, entry: _DesktopEntry, scope: DesktopScope, command: DesktopCommand) -> DesktopResult:
        """在唯一执行锁内替换变更的信封并调用原生端口。"""
        if entry.session is not None and entry.scope != scope:
            await self._release_activity(entry)
            await entry.session.close()
            entry.session = None
            scope.activity.require_open()
        if entry.session is None:
            entry.session = await self._factory()
        scope.activity.require_open()
        if entry.activity is None:
            entry.scope = scope
            entry.activity = scope.activity
            scope.activity.on_close = partial(self._end_activity, scope.session_id)
        if isinstance(command, ListDesktopWindows):
            return await entry.session.list_windows()
        if isinstance(command, ObserveDesktopWindow):
            return await entry.session.observe(command.window, screenshot=command.screenshot)
        if isinstance(command, ValidateDesktopObservation):
            await entry.session.validate_observation(command.window, command.observation)
            return None
        if isinstance(command, ActivateDesktopWindow):
            return await entry.session.activate(command.window)
        if isinstance(command, DesktopInput):
            return await entry.session.input(command)
        raise TypeError("Unsupported desktop command")

    async def _release_activity(self, entry: _DesktopEntry) -> None:
        """同步空闲期间的 Esc 退出状态，不让 reset 或信封切换清除本轮停止决定。"""
        activity = entry.activity
        if activity is None or entry.session is None:
            return
        if entry.ending is None:
            entry.ending = asyncio.create_task(entry.session.end_activity())
        try:
            if await entry.ending:
                activity.stopped = True
        except BaseException:
            activity.stopped = True
            raise
        finally:
            if entry.activity is activity:
                entry.activity = None
                entry.ending = None

    async def _end_activity(self, session_id: str, activity: DesktopActivity) -> None:
        """工具排空后收束本轮活动，不排在其他会话的输入或安装之后。"""
        entry = self._entries.get(session_id)
        if entry is None or entry.closed or entry.activity is not activity:
            return
        if entry.active is not None:
            await self.close_session(session_id)
            return
        try:
            await self._release_activity(entry)
        except BaseException:
            await self._close(session_id, entry, reset=False)
            raise

    async def reset_session(self, session_id: str, activity: DesktopActivity) -> None:
        """回收桌面会话；中止尚未完成的输入时，不允许本轮自动恢复。"""
        entry = self._entries.get(session_id)
        if entry is None:
            return
        if activity.closed or (entry.activity is not None and entry.activity is not activity):
            raise DesktopError("desktop_busy", "Cannot reset another turn's desktop activity")
        if entry.active is not None and entry.activity is not None:
            entry.activity.stopped = True
        await self._close(session_id, entry, reset=True)

    async def close_session(self, session_id: str) -> None:
        """先禁止旧条目继续执行，再共享可重试的资源回收任务。"""
        entry = self._entries.get(session_id)
        if entry is None:
            return
        await self._close(session_id, entry, reset=False)

    async def _close(self, session_id: str, entry: _DesktopEntry, *, reset: bool) -> None:
        """关闭、重置和并发等待者共用同一份资源回收任务。"""
        entry.closed = True
        closing = entry.closing
        if closing is None or (closing.done() and (closing.cancelled() or closing.exception() is not None)):
            closing = asyncio.create_task(self._close_entry(session_id, entry, reset=reset))
            entry.closing = closing
        await asyncio.shield(closing)

    async def _close_entry(self, session_id: str, entry: _DesktopEntry, *, reset: bool) -> None:
        """回收活动调用及原生进程，完成前保留所有权供失败重试。"""
        try:
            if entry.active is not None:
                entry.active.cancel()
                await asyncio.gather(entry.active, return_exceptions=True)
            elif reset or entry.ending is not None:
                await self._release_activity(entry)
        finally:
            if entry.session is not None:
                await entry.session.close()
            if self._entries.get(session_id) is entry:
                del self._entries[session_id]

    async def close(self) -> None:
        """拒绝新调用并关闭全部会话，等待方取消不会中断后台回收。"""
        self._closed = True
        closing = self._closing
        if closing is None or (closing.done() and (closing.cancelled() or closing.exception() is not None)):
            closing = asyncio.create_task(self._close_all())
            self._closing = closing
        await asyncio.shield(closing)

    async def _close_all(self) -> None:
        """尝试收束每个会话并保留所有关闭失败。"""
        outcomes = await asyncio.gather(*(self.close_session(key) for key in tuple(self._entries)), return_exceptions=True)
        failures = [outcome for outcome in outcomes if isinstance(outcome, BaseException)]
        if failures:
            raise BaseExceptionGroup("Desktop cleanup failed", failures)


if __name__ == '__main__':
    pass
