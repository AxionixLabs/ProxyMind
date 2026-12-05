# -*- coding: utf-8 -*-

import math

import pytest

from frontends.tui.core.frame_clock import FrameClock


@pytest.mark.parametrize("interval", [0.016, 0.032, 0.1])
@pytest.mark.parametrize("origin", [0.0, 123456.0])
def test_frame_clock_render_cost_does_not_accumulate(interval, origin):
    clock = FrameClock(interval, now=origin)
    for index in range(1, 1001):
        now = origin + index * interval
        assert clock.deadline == pytest.approx(now, abs=1e-9, rel=0)
        assert clock.advance(now=now) == pytest.approx(interval, abs=1e-9)
        assert clock.delay(now=now + interval / 4) == pytest.approx(interval * 0.75, abs=1e-9)


def test_frame_clock_skips_stall_without_replaying_frames():
    clock = FrameClock(0.032, now=0.0)
    assert clock.advance(now=0.25) == pytest.approx(0.25)
    assert clock.deadline == pytest.approx(0.256)
    assert clock.delay(now=0.27) == pytest.approx(0.018)
    assert clock.advance(now=0.288) == pytest.approx(0.038)
    assert clock.deadline == pytest.approx(0.320)


@pytest.mark.parametrize("interval", [0, -1, math.inf, math.nan])
def test_frame_clock_rejects_invalid_interval(interval):
    with pytest.raises(ValueError):
        FrameClock(interval, now=0.0)
