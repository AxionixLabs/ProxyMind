# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import contextlib
import contextvars
import typing
from dataclasses import dataclass

from ..core.activity import ActivityLease


@dataclass
class ActivityHandoff(object):
    """保存当前任务结果接管活动区域的状态。"""
    lease: ActivityLease | None
    deferred: bool
    consumed: bool = False


class ActivityHandoffState(object):
    """隔离每个异步上下文中的活动区域交接状态。"""

    def __init__(self) -> None:
        self._current = contextvars.ContextVar[ActivityHandoff | None](
            "tui_activity_handoff",
            default=None,
        )

    @contextlib.contextmanager
    def bind(
        self,
        lease: ActivityLease | None,
        *,
        deferred: bool,
    ) -> contextlib.AbstractContextManager[ActivityHandoff]:
        """在当前异步上下文绑定一次性活动区域交接。"""
        handoff = ActivityHandoff(lease=lease, deferred=deferred)
        token = self._current.set(handoff)
        try:
            yield handoff
        finally:
            self._current.reset(token)

    def consume(
        self,
        *,
        deferred: bool,
        freeze: typing.Callable[[ActivityLease], None],
    ) -> ActivityLease | None:
        """消费当前交接，并在延迟提交前冻结活动区域。"""
        handoff = self._current.get()
        if handoff is None or handoff.consumed:
            return None

        lease = handoff.lease
        if lease is None:
            handoff.consumed = True
            return None

        if deferred and not handoff.deferred:
            freeze(lease)
            handoff.deferred = True

        handoff.consumed = True
        return lease


@dataclass
class CommandLayoutHandoff(object):
    """保存命令结果接管活动区域前的业务同步状态。"""
    consumed: bool = False


class CommandLayoutState(object):
    """拥有命令布局 handoff，并保持创建任务时的上下文隔离。"""

    def __init__(self) -> None:
        self._current = contextvars.ContextVar[CommandLayoutHandoff | None](
            "tui_command_layout",
            default=None,
        )

    @property
    def pending(self) -> bool:
        """返回当前上下文是否仍等待首个业务结果。"""
        handoff = self._current.get()
        return handoff is not None and not handoff.consumed

    def begin(self) -> None:
        """在当前上下文开始一次新的命令布局交接。"""
        self.cancel()
        self._current.set(CommandLayoutHandoff())

    def consume(self) -> bool:
        """消费当前上下文的命令布局交接。"""
        handoff = self._current.get()
        if handoff is None or handoff.consumed:
            return False
        handoff.consumed = True
        return True

    def cancel(self) -> None:
        """清除当前异步上下文中的命令布局交接。"""
        self._current.set(None)


if __name__ == '__main__':
    pass
