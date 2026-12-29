# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing
from collections.abc import (
    Awaitable,
    Callable,
)
from dataclasses import dataclass

__all__ = ("ProcessResourceOwner",)


AsyncClose: typing.TypeAlias = Callable[[], Awaitable[None]]
CloseFailureObserver: typing.TypeAlias = Callable[[str, BaseException], None]


@dataclass(frozen=True, slots=True)
class _CloseStep:
    name: str
    close: AsyncClose


class ProcessResourceOwner:
    """单一持有进程共享资源的关闭顺序和重试进度。

    所有资源由组合根创建并注入。每次关闭按序尝试全部待处理步骤，
    只保留失败或被取消的步骤供后续调用重试。
    """

    def __init__(
        self,
        *,
        close_subscription: AsyncClose,
        cancel_service_startup: AsyncClose,
        close_approvals: AsyncClose,
        close_javascript: AsyncClose,
        close_desktop: AsyncClose,
        close_workspace: AsyncClose,
        close_execution: AsyncClose,
        close_service: AsyncClose,
        observe_failure: CloseFailureObserver,
    ) -> None:
        """冻结资源关闭顺序。"""

        self._pending: tuple[_CloseStep, ...] = (
            _CloseStep("subscription", close_subscription),
            _CloseStep("service_startup", cancel_service_startup),
            _CloseStep("approvals", close_approvals),
            _CloseStep("javascript", close_javascript),
            _CloseStep("desktop", close_desktop),
            _CloseStep("workspace", close_workspace),
            _CloseStep("execution", close_execution),
            _CloseStep("service", close_service),
        )
        self._close_lock = asyncio.Lock()
        self._observe_failure = observe_failure

    async def close(self) -> None:
        """串行尝试所有待关闭资源，收尾后再传播单项异常或异常组。"""
        async with self._close_lock:
            remaining: list[_CloseStep] = []
            failures: list[BaseException] = []
            for step in self._pending:
                try:
                    await step.close()
                except BaseException as error:
                    remaining.append(step)
                    failures.append(error)
                    try:
                        self._observe_failure(step.name, error)
                    except BaseException as observation_error:
                        failures.append(observation_error)
            self._pending = tuple(remaining)
            if len(failures) == 1:
                raise failures[0]
            if failures:
                raise BaseExceptionGroup("Process resource cleanup failed", failures)


if __name__ == '__main__':
    pass
