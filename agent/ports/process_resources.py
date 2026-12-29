# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

__all__ = ("ProcessResourcePort",)


@typing.runtime_checkable
class ProcessResourcePort(typing.Protocol):
    """定义进程级共享资源的有序关闭契约。

    实现方必须串行化并发关闭。单项失败或取消后仍须尝试其余资源，最后传播
    原异常或多项异常组。再次调用时只按原顺序重试未成功的步骤。
    """

    async def close(self) -> None:
        """按依赖逆序关闭全部进程资源。"""
        ...


if __name__ == '__main__':
    pass
