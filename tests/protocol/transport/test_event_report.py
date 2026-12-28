# -*- coding: utf-8 -*-

import asyncio

import pytest

from protocol.transport import events
from protocol.transport.events import (
    EventReport,
    EventReportPool,
)
from protocol.schema.stream_events import parse_stream_event
from protocol.transport.session_views import (
    open_session_view_access,
    post_stream_event,
)


def test_report_binds_typed_stream_metadata() -> None:
    report = EventReport("cid", "sid")
    event = parse_stream_event({
        "type": "turn.started",
        "proto": "runtime.v1",
        "cid": "cid",
        "sid": "sid",
        "turn_id": "turn_test",
        "event_seq": 1,
        "presentation_epoch": 2,
        "round": 3,
    })

    report.bind_event(event)

    assert report.proto == "runtime.v1"
    assert report.presentation_epoch == 2
    assert report.round == 3

    report.emit({"type": "probe"})
    queued = report.q.get_nowait()
    assert queued["presentation_epoch"] == 2
    assert queued["proto"] == "runtime.v1"
    assert not {"seq", "event_seq"}.intersection(queued)


@pytest.mark.anyio
async def test_wrong_protocol_is_rejected_before_signing_or_queueing() -> None:
    report = EventReport("cid", "sid")
    invalid = {"type": "ping", "proto": "unsupported.v1"}
    with pytest.raises(ValueError, match="runtime.v1"):
        parse_stream_event(invalid)
    with pytest.raises(ValueError, match="protocol mismatch"):
        report.emit(invalid)
    assert report.q.empty()
    with pytest.raises(ValueError, match="runtime.v1"):
        await post_stream_event("cid", "sid", invalid)
    with pytest.raises(ValueError, match="session view protocol"):
        await open_session_view_access("cid", "sid", proto="unsupported.v1")


def test_report_resets_turn_round_and_keeps_default_proto() -> None:
    report = EventReport("cid", "sid")
    report.set_round(3)
    report.presentation_epoch = 2

    report.begin_turn("next")

    assert report.proto == report.default_proto() == "runtime.v1"
    assert report.presentation_epoch == 1
    assert report.round == 1


@pytest.mark.anyio
async def test_worker_preserves_transport_converted_cancellation(monkeypatch) -> None:
    started = asyncio.Event()

    async def post_event(*_args, **_kwargs) -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise OSError("transport converted cancellation")

    monkeypatch.setattr(events, "post_stream_event", post_event)
    report = EventReport("cid", "sid")
    report.emit({"type": "probe"})
    await report.open()
    await started.wait()

    worker = report.worker
    assert worker is not None
    worker.cancel()

    with pytest.raises(asyncio.CancelledError):
        await worker

    await report.close(drain=False)
    assert report.worker is None


@pytest.mark.anyio
@pytest.mark.parametrize("drain", (True, False))
async def test_close_exposes_worker_failure(drain: bool) -> None:
    report = EventReport("cid", "sid")
    report.emit({"type": "probe"})

    async def fail() -> None:
        raise RuntimeError("worker failed")

    report.work = fail
    await report.open()
    await asyncio.sleep(0)

    with pytest.raises(RuntimeError, match="worker failed"):
        await asyncio.wait_for(report.close(drain=drain), timeout=1.0)

    assert report.worker is None


@pytest.mark.anyio
async def test_close_drains_events_in_order(monkeypatch) -> None:
    posted: list[int] = []

    async def post_event(_cid, _sid, event, *, timeout) -> None:
        _ = timeout
        posted.append(event["index"])

    monkeypatch.setattr(events, "post_stream_event", post_event)
    report = EventReport("cid", "sid")
    report.emit({"type": "probe", "index": 1})
    report.emit({"type": "probe", "index": 2})
    await report.open()

    await report.close()

    assert posted == [1, 2]
    assert report.worker is None


@pytest.mark.anyio
async def test_interrupted_close_discards_pending_events(monkeypatch) -> None:
    started = asyncio.Event()

    async def post_event(*_args, **_kwargs) -> None:
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(events, "post_stream_event", post_event)
    report = EventReport("cid", "sid")
    report.emit({"type": "probe"})
    await report.open()
    await started.wait()

    await asyncio.wait_for(report.close(drain=False), timeout=1.0)

    assert report.worker is None


@pytest.mark.anyio
async def test_report_pool_reuses_session_worker(
    monkeypatch,
) -> None:
    posted: list[int] = []

    async def post_event(_cid, _sid, event, *, timeout) -> None:
        _ = timeout
        posted.append(event["index"])

    monkeypatch.setattr(events, "post_stream_event", post_event)
    pool = EventReportPool()

    first = await pool.acquire("cid", "sid")
    first.emit({"type": "probe", "index": 1})

    second = await pool.acquire("cid", "sid")
    second.emit({"type": "probe", "index": 2})

    await pool.close_session("cid", "sid")

    assert second is first
    assert posted == [1, 2]
    assert first.worker is None


@pytest.mark.anyio
async def test_closed_report_pool_rejects_new_sessions() -> None:
    pool = EventReportPool()
    await pool.close()

    with pytest.raises(RuntimeError, match="pool is closed"):
        await pool.acquire("cid", "sid")
