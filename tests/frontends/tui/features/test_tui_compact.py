# -*- coding: utf-8 -*-

import asyncio
import functools
from types import SimpleNamespace
from unittest.mock import (
    Mock,
    patch,
)

import pytest

from agent.adapters.protocol.context_usage import context_usage_record
from agent.application.turns.compact_result import CompactEvent
from agent.harness.execution import compaction as compact_mode
from frontends.tui.features import conversation
from agent.domain.policies import preset_permissions
from protocol.schema.stream_events import parse_stream_event


def _compact_event(status="completed", *, before_items=None, after_items=None, latency_ms=None):
    return CompactEvent(
        status, cid="cid", sid="sid", item_id="compaction-1",
        message={
            "started": "Context compacting...",
            "failed": "Could not generate a context summary.",
            "completed": "Context compacted.",
        }[status],
        presentation_epoch=1,
        event_seq=1 if status == "started" else 2,
        reason="summary_failed" if status == "failed" else "user_requested",
        before_items=before_items, after_items=after_items, latency_ms=latency_ms,
        error_type="summary_failed" if status == "failed" else None,
        retryable=True if status == "failed" else None,
    )


class _Compactor:
    async def stream(self, **_kwargs):
        raise AssertionError("test must supply a compaction stream")
        yield


def test_manual_progress_clock_starts_at_kernel_started_and_ignores_duplicates() -> None:
    status = conversation.CompactLiveStatus()
    assert status.snapshot().started_at is None
    with patch("frontends.tui.features.conversation.time.perf_counter", return_value=12.0) as clock:
        status.running(CompactEvent(status="started", item_id="compact_1"))
        clock.return_value = 50.0
        status.running(CompactEvent(status="started", item_id="compact_1"))
        assert status.snapshot().started_at == 12.0
        status.failed("failure")
        status.running(CompactEvent(status="started", item_id="compact_2"))
        assert status.snapshot().done
        assert status.snapshot().started_at == 12.0


class _DiscardTranscriptWriter(object):
    def open(self) -> None:
        return None

    def append(self, *_args, **_kwargs) -> None:
        return None

    def close(self) -> None:
        return None


class _TranscriptStore(object):
    def path_for_session(self, _session_id: str) -> str:
        return "D:/sessions/session.jsonl"

    def writer(self, *_args, **_kwargs) -> _DiscardTranscriptWriter:
        return _DiscardTranscriptWriter()


class _CompactionSession:
    """把测试宿主的会话状态适配为压缩用例端口。"""

    def __init__(self, host) -> None:
        self._host = host

    @property
    def workspace_root(self) -> str:
        return str(self._host.history_workspace)

    @property
    def permissions(self):
        return self._host.permissions

    @property
    def transcript_factory(self):
        return self._host.transcripts.writer

    def snapshot(self):
        return self._host.conversation.snapshot()

    def transcript_path_for_session(self, sid):
        return self._host.transcripts.path_for_session(sid)


    async def await_cleanup(self, awaitable):
        return await self._host.await_cleanup(awaitable)

    def queue_turn_context(self, contexts):
        self._host.conversation.queue_turn_context(contexts)

    def record_context_usage(self, record):
        self._host.conversation.record_context_usage(record)

    def record_compaction(self, event):
        return None


async def _compact(host, **kwargs):
    return await compact_mode.compact_conversation(
        _CompactionSession(host),
        _Compactor(),
        **kwargs,
    )


class _CompactHost(object):
    def __init__(self, tmp_path) -> None:
        self.history_workspace = str(tmp_path)
        self.permissions = preset_permissions("auto")
        self.transcripts = _TranscriptStore()
        self.conversation = SimpleNamespace(
            snapshot=lambda: {"cid": "cid", "sid": "sid"},
            queue_turn_context=lambda *_args, **_kwargs: None,
        )

    async def await_cleanup(self, awaitable):
        return await awaitable


@pytest.mark.anyio
async def test_compact_empty_stream_finishes_unknown_activity_status(monkeypatch) -> None:
    snapshots = []

    async def empty_stream(self, **_kwargs):
        if False:
            yield {}

    class ConversationStub(object):
        def snapshot(self):
            return {"cid": "cid", "sid": "sid"}

    class ApplicationHostStub(object):
        conversation = ConversationStub()
        history_workspace = "."
        permissions = preset_permissions("auto")
        transcripts = _TranscriptStore()

        def __init__(self):
            self.views = []
            self.activity = SimpleNamespace(
                enabled=True,
                start_compact=self._start_compact,
            )
            self.frontend = SimpleNamespace(
                application=SimpleNamespace(
                    emit=self.views.append,
                    viewport=SimpleNamespace(width=80),
                ),
            )

        async def _start_compact(self, snapshot):
            snapshots.append(snapshot)

        async def await_cleanup(self, awaitable):
            return await awaitable


    monkeypatch.setattr(_Compactor, "stream", empty_stream)

    host = ApplicationHostStub()
    status = await conversation.compact_current_conversation(
        host,
        functools.partial(_compact, host),
        pref_config={},
    )
    conversation.render_compact_result(host, status)

    final = snapshots[0]()
    assert final.done is True
    assert final.message == "Lost contact with context compaction; outcome unknown."
    status = next(view for view in host.views if view.type == "tui.compact.status")
    assert status.renderable.plain_text == (
        "• Lost contact with context compaction; outcome unknown."
    )


@pytest.mark.anyio
async def test_compact_success_is_committed_to_tui(monkeypatch) -> None:
    closed = []
    async def completed_stream(self, **_kwargs):
        try:
            yield context_usage_record(parse_stream_event({
                "type": "context.usage.updated", "proto": "runtime.v1",
                "cid": "cid", "sid": "sid", "turn_id": "",
                "event_seq": 11, "presentation_epoch": 1,
                "context_usage": {
                    "model_context_window": 100_000,
                    "last_token_usage": {"total_tokens": 13_000},
                    "total_token_usage": {
                        "total_tokens": 250_000, "input_tokens": 240_000,
                        "cached_input_tokens": 180_000, "cache_write_input_tokens": 0,
                        "output_tokens": 10_000, "reasoning_output_tokens": 0,
                        "reported_calls": 3, "unreported_calls": 0,
                    },
                    "usage_source": "estimate", "model": "test-model", "route": "responses",
                },
            }))
            yield _compact_event(before_items=18, after_items=6, latency_ms=86420)
        finally:
            closed.append(True)

    class ApplicationHostStub(object):
        transcripts = _TranscriptStore()
        history_workspace = "."
        permissions = preset_permissions("auto")
        conversation = SimpleNamespace(
            snapshot=lambda: {"cid": "cid", "sid": "sid"},
            record_context_usage=Mock(),
        )

        def __init__(self):
            self.views = []
            self.activity = SimpleNamespace(enabled=False)
            self.frontend = SimpleNamespace(
                application=SimpleNamespace(
                    emit=self.views.append,
                    viewport=SimpleNamespace(width=80),
                ),
            )

        async def await_cleanup(self, awaitable):
            return await awaitable


    monkeypatch.setattr(_Compactor, "stream", completed_stream)

    host = ApplicationHostStub()
    result = await conversation.compact_current_conversation(
        host,
        functools.partial(_compact, host),
        pref_config={},
    )
    conversation.render_compact_result(host, result)

    record = host.conversation.record_context_usage.call_args.args[0]
    assert record.last_total_tokens == 13_000
    assert record.total_token_usage.total_tokens == 250_000
    assert closed == [True]

    status = next(view for view in host.views if view.type == "tui.compact.status")
    assert status.renderable.plain_text == (
        "• Context compacted  · 1m26s"
    )


@pytest.mark.anyio
async def test_compact_cancellation_clears_animation_without_failure(
    monkeypatch,
) -> None:
    started = asyncio.Event()

    async def pending_stream(self, **_kwargs):
        started.set()
        await asyncio.Future()
        if False:
            yield {}

    class ApplicationHostStub(object):
        transcripts = _TranscriptStore()
        history_workspace = "."
        permissions = preset_permissions("auto")
        conversation = SimpleNamespace(
            snapshot=lambda: {"cid": "cid", "sid": "sid"},
        )

        def __init__(self):
            self.views = []
            self.stopped = []
            self.activity = SimpleNamespace(
                enabled=True,
                start_compact=self._start_compact,
            )
            self.frontend = SimpleNamespace(
                application=SimpleNamespace(
                    emit=self.views.append,
                    viewport=SimpleNamespace(width=80),
                ),
            )

        async def _start_compact(self, _snapshot):
            return None

        async def await_cleanup(self, awaitable):
            return await awaitable


    monkeypatch.setattr(_Compactor, "stream", pending_stream)

    host = ApplicationHostStub()
    task = asyncio.create_task(conversation.compact_current_conversation(
        host,
        functools.partial(_compact, host),
        pref_config={},
    ))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert host.stopped == []
    assert any(view.type == "tui.compact.status" for view in host.views)
    interrupted = next(
        view for view in host.views
        if view.type == "tui.compact.status"
    )
    assert interrupted.renderable.plain_text == "• Stopped waiting for context compaction; outcome unknown."


def test_fork_interruption_uses_the_shared_neutral_prefix() -> None:
    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(
                emit=views.append,
                viewport=SimpleNamespace(width=80),
            ),
        ),
    )

    conversation.render_fork_interrupted(host)

    assert "".join(
        text for _style, text in views[0].renderable.fragments
    ) == "• Conversation fork · interrupted"


@pytest.mark.anyio
async def test_manual_compaction_preserves_progress_and_transcript_metadata(monkeypatch, tmp_path) -> None:
    async def stream(self, **_kwargs):
        yield _compact_event("started")
        yield _compact_event(before_items=20, after_items=5, latency_ms=86420)

    host = _CompactHost(tmp_path)
    writer = Mock()
    host.transcripts = SimpleNamespace(
        path_for_session=lambda _sid: "session.jsonl", writer=Mock(return_value=writer),
    )
    progress = []
    monkeypatch.setattr(_Compactor, "stream", stream)
    result = await _compact(host, pref_config={}, source="test", on_progress=progress.append)
    assert progress[0].status == "started"
    assert progress[0].item_id == result.event.item_id == "compaction-1"
    assert result.before_items == 20
    assert result.after_items == 5
    assert result.latency_ms == 86420
    payload = writer.append.call_args.kwargs["payload"]
    assert payload["cid"] == "cid"
    assert payload["sid"] == "sid"
    assert payload["turn_id"] == ""
    assert payload["item_id"] == "compaction-1"
    assert payload["presentation_epoch"] == 1
    assert payload["latency_ms"] == 86420
    writer.close.assert_called_once()


if __name__ == '__main__':
    pass
