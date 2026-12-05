# -*- coding: utf-8 -*-
# Notes: ==== Mind™ ====

import math


class FrameClock:
    """单调时钟上的固定节拍；错过的帧直接跳过，不补播。"""

    def __init__(self, interval: float, *, now: float) -> None:
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("frame interval must be finite and positive")
        self.interval = interval
        self._origin = now
        self._previous = now
        self._index = 1

    @property
    def deadline(self) -> float:
        return self._origin + self._index * self.interval

    def _skip_expired(self, now: float) -> None:
        self._index = max(self._index, math.floor((now - self._origin) / self.interval) + 1)
        # 浮点边界可能使计算出的截止时间仍等于当前时刻。
        if self.deadline <= now:
            self._index += 1

    def delay(self, *, now: float) -> float:
        """扣除渲染耗时，跳过已错过的截止时间。"""
        if now > self.deadline:
            self._skip_expired(now)
        return max(0.0, self.deadline - now)

    def advance(self, *, now: float) -> float:
        """消耗一帧并返回真实时间增量，不限制业务耗时。"""
        elapsed = max(0.0, now - self._previous)
        self._previous = max(self._previous, now)
        self._index += 1
        self._skip_expired(now)
        return elapsed


if __name__ == '__main__':
    pass
