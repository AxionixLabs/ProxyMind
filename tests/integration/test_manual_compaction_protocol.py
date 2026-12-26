# -*- coding: utf-8 -*-

import contextlib
import json
import typing
from dataclasses import dataclass
from unittest.mock import (
    AsyncMock,
    patch,
)

import httpx
import pytest

from agent.adapters.protocol.compaction import (
    ProtocolCompactionClient,
    ProtocolCompactionRecovery,
)
from agent.ports.compaction import CompactionRecoveryError
from agent.protocol.context_usage import ContextUsageRecord
from protocol.client import compact
from protocol.client import session_replay
from protocol.schema.json_value import (
    JsonObject,
    JsonValue,
)
from protocol.schema.stream_events import (
    parse_compact_event,
    parse_stream_event,
)


def _event(status: str, **fields: JsonValue) -> JsonObject:
    payload: JsonObject = {
        "proto": "runtime.v1",
        "type": f"context.compaction.{status}",
        "cid": "cid-1",
        "sid": "sid-1",
        "turn_id": "",
        "item_id": "compaction-1",
        "item_kind": "context_compaction",
        "item_status": "in_progress" if status == "started" else status,
        "phase": "standalone",
        "trigger": "manual",
        "reason": "user_requested",
        "presentation_epoch": 1,
    }
    if status == "failed":
        payload.update(
            reason="operation_failed",
            error_type="operation_failed",
            retryable=True,
        )
    payload.update(fields)
    return payload


class _SseBody(httpx.AsyncByteStream):
    def __init__(self, content: str) -> None:
        self.content = content.encode("utf-8")

    async def __aiter__(self) -> typing.AsyncIterator[bytes]:
        for offset in range(0, len(self.content), 7):
            yield self.content[offset:offset + 7]


@dataclass
class _CompactExchange:
    requests: list[httpx.Request]
    response: httpx.Response
    client: httpx.AsyncClient


@contextlib.contextmanager
def _compact_http(
    events: list[JsonValue],
    *,
    raw_body: str | None = None,
    status_code: int = 200,
    error: httpx.RequestError | None = None,
) -> typing.Iterator[_CompactExchange]:
    requests: list[httpx.Request] = []
    body = raw_body if raw_body is not None else ": heartbeat\n\n" + "".join(
        f"data: {json.dumps(event)}\n\n" for event in events
    )
    response = httpx.Response(
        status_code,
        headers={"content-type": "text/event-stream"},
        stream=_SseBody(body),
    )

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if error is not None:
            raise error
        return response

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    with (
        patch("protocol.transport.streaming.httpx.AsyncClient", return_value=client),
        patch.object(compact, "build_service_headers", return_value={}),
        patch.object(
            compact.service_endpoints,
            "endpoint",
            return_value="https://appserver.test/v1/sessions/compact",
        ),
    ):
        yield _CompactExchange(requests, response, client)


async def _collect():
    return [
        event async for event in ProtocolCompactionClient().stream(
            cid="cid-1", sid="sid-1", pref_config={},
        )
    ]


@pytest.mark.anyio
async def test_manual_compaction_consumes_current_server_sse_and_closes_at_terminal() -> None:
    with _compact_http([
        _event("started", event_seq=10),
        _event("completed", event_seq=11, before_items=18, after_items=6, latency_ms=86420),
        {"type": "must-not-consume-after-terminal"},
    ]) as exchange:
        async with contextlib.aclosing(ProtocolCompactionClient().stream(
            cid="cid-1", sid="sid-1", pref_config={},
        )) as stream:
            started = await anext(stream)
            assert not exchange.response.is_closed
            completed = await anext(stream)
            assert exchange.response.is_closed
            assert exchange.client.is_closed
            events = [started, completed]

    assert [event.status for event in events] == ["started", "completed"]
    assert events[-1].message == "Context compacted."
    assert events[-1].before_items == 18
    assert events[-1].after_items == 6
    assert events[-1].latency_ms == 86420
    assert events[-1].cid == "cid-1"
    assert events[-1].sid == "sid-1"
    assert events[-1].turn_id == ""
    assert events[-1].item_id == events[0].item_id == "compaction-1"
    assert events[-1].event_seq == 11
    assert events[-1].presentation_epoch == 1
    assert len(exchange.requests) == 1
    request = exchange.requests[0]
    assert request.method == "POST"
    assert request.url.path == "/v1/sessions/compact"
    payload = json.loads(request.content)
    assert payload["cid"] == "cid-1"
    assert payload["sid"] == "sid-1"
    assert payload["strategy"] == "memento"
    assert exchange.response.is_closed
    assert exchange.client.is_closed


@pytest.mark.anyio
async def test_manual_compaction_delivers_usage_before_closed_terminal() -> None:
    usage: JsonObject = {
        "type": "context.usage.updated", "proto": "runtime.v1",
        "cid": "cid-1", "sid": "sid-1", "turn_id": "",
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
    }
    with _compact_http([
        _event("started", event_seq=10), usage, usage,
        _event("completed", event_seq=12, before_items=18, after_items=6),
    ]) as exchange:
        async with contextlib.aclosing(ProtocolCompactionClient().stream(
            cid="cid-1", sid="sid-1", pref_config={},
        )) as events:
            await anext(events)
            record = await anext(events)
            assert isinstance(record, ContextUsageRecord)
            assert record.last_total_tokens == 13_000
            assert record.total_token_usage is not None
            assert record.total_token_usage.total_tokens == 250_000
            assert not exchange.response.is_closed
            completed = await anext(events)
            assert completed.status == "completed"
            assert exchange.response.is_closed
            assert exchange.client.is_closed


@pytest.mark.anyio
@pytest.mark.parametrize("field", ["cid", "sid", "turn_id"])
async def test_manual_compaction_rejects_usage_for_other_operation(field) -> None:
    usage: JsonObject = {
        "type": "context.usage.updated", "proto": "runtime.v1",
        "cid": "cid-1", "sid": "sid-1", "turn_id": "",
        "event_seq": 11, "presentation_epoch": 1,
        "context_usage": {
        "model_context_window": None, "last_token_usage": None,
        "total_token_usage": None, "usage_source": "unknown",
        "model": "test-model", "route": "responses",
        },
    }
    usage[field] = "other"
    with _compact_http([_event("started", event_seq=10), usage]) as exchange:
        with pytest.raises(ValueError, match="does not match"):
            await _collect()
        assert exchange.response.is_closed
        assert exchange.client.is_closed


@pytest.mark.anyio
@pytest.mark.parametrize(("error_type", "message"), [
    ("operation_failed", "Context compaction failed. Please try again."),
    ("summary_failed", "Could not generate a context summary."),
    ("persist_failed", "Failed to save the compacted context. Please try again."),
    ("cas_conflict", "Conversation changed while compacting. Please try again."),
])
async def test_manual_compaction_maps_server_failure_without_event_sequence(
    error_type: str,
    message: str,
) -> None:
    with _compact_http([_event("failed", error_type=error_type)]) as exchange:
        async with contextlib.aclosing(ProtocolCompactionClient().stream(
            cid="cid-1", sid="sid-1", pref_config={},
        )) as stream:
            events = [await anext(stream)]
            assert exchange.response.is_closed
            assert exchange.client.is_closed

    assert [event.status for event in events] == ["failed"]
    assert events[0].message == message
    assert events[0].error_type == error_type
    assert events[0].retryable is True
    assert events[0].event_seq is None
    assert events[0].latency_ms is None
    assert len(exchange.requests) == 1
    assert exchange.response.is_closed
    assert exchange.client.is_closed


def test_manual_failure_does_not_weaken_chat_event_sequence_requirement() -> None:
    payload = _event("failed")

    assert parse_compact_event(payload).event_seq is None
    with pytest.raises(ValueError, match="event_seq"):
        parse_stream_event(payload)


@pytest.mark.anyio
@pytest.mark.parametrize("wire_events", [[], [_event("started", event_seq=1)]])
async def test_manual_compaction_incomplete_stream_keeps_unknown_without_resubmission(wire_events) -> None:
    with _compact_http(wire_events) as exchange:
        events = await _collect()

    assert events[-1].status == "unknown"
    if wire_events:
        assert events[-1].item_id == "compaction-1"
        assert events[-1].event_seq == 1
    assert all(event.status != "completed" for event in events)
    assert len(exchange.requests) == 1
    assert exchange.response.is_closed
    assert exchange.client.is_closed


@pytest.mark.anyio
async def test_manual_recovery_paginates_real_wire_and_preserves_terminal_metadata() -> None:
    requests = []

    def handle(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.url.path == "/v1/events/replay"
        first = request.url.params["after_seq"] == "1"
        return httpx.Response(200, json={"ok": True, "data": {
            "context_usage": None,
            "events": [_event("started", event_seq=2)] if first else [_event("completed", event_seq=3, latency_ms=86420)],
            "next_seq": 2 if first else 3, "gap": "none", "has_more": first,
        }})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    with (
        patch.object(session_replay, "open_session_view_access", AsyncMock(return_value={"vt": "test-token"})),
        patch.object(session_replay.httpx, "AsyncClient", return_value=client),
    ):
        events = await ProtocolCompactionRecovery().load("cid-1", "sid-1", after_seq=1)
    assert [event.status for event in events] == ["started", "completed"]
    assert events[-1].latency_ms == 86420
    assert events[-1].item_id == "compaction-1"
    assert [request.url.params["after_seq"] for request in requests] == ["1", "2"]
    assert client.is_closed


@pytest.mark.anyio
@pytest.mark.parametrize("invalid", [
    _event("completed", event_seq=2, cid="other"),
    _event("completed", event_seq=1),
    _event("completed", event_seq=4),
    _event("completed", event_seq=2, latency_ms=-1),
])
async def test_manual_recovery_rejects_invalid_identity_sequence_or_timing(invalid) -> None:
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={"ok": True, "data": {
        "context_usage": None, "events": [invalid], "next_seq": 3, "gap": "none", "has_more": False,
    }})))
    with (
        patch.object(session_replay, "open_session_view_access", AsyncMock(return_value={"vt": "private-token"})),
        patch.object(session_replay.httpx, "AsyncClient", return_value=client),
        pytest.raises(CompactionRecoveryError) as failure,
    ):
        await ProtocolCompactionRecovery().load("cid-1", "sid-1", after_seq=1)
    assert "private-token" not in str(failure.value)
    assert client.is_closed


@pytest.mark.anyio
@pytest.mark.parametrize(("status_code", "message"), [
    (404, "There is no conversation history to compact."),
    (409, "Conversation is busy or changed. Try /compact again after the current operation finishes."),
    (502, "Lost contact with context compaction; remote outcome unknown."),
])
async def test_manual_compaction_http_failure_is_local_and_not_retried(
    status_code: int,
    message: str,
) -> None:
    with _compact_http([], status_code=status_code) as exchange:
        events = await _collect()

    assert [event.status for event in events] == ["unknown" if status_code >= 500 else "failed"]
    assert events[0].message == message
    assert len(exchange.requests) == 1
    assert exchange.response.is_closed
    assert exchange.client.is_closed


@pytest.mark.anyio
async def test_manual_compaction_timeout_keeps_unknown_without_resubmission() -> None:
    with _compact_http([], error=httpx.ReadTimeout("timeout")) as exchange:
        events = await _collect()

    assert [event.status for event in events] == ["unknown"]
    assert len(exchange.requests) == 1
    assert exchange.client.is_closed


@pytest.mark.anyio
async def test_manual_compaction_corrupt_json_is_not_skipped_before_success() -> None:
    with _compact_http([], raw_body=(
        "data: {invalid\n\n"
        f"data: {json.dumps(_event('completed'))}\n\n"
    )) as exchange:
        events = await _collect()

    assert [event.status for event in events] == ["unknown"]
    assert exchange.response.is_closed
    assert exchange.client.is_closed


@pytest.mark.anyio
@pytest.mark.parametrize("payload", [
    [],
    {"type": "conversation.compact", "summary": "old wire format"},
    _event("completed", cid="another-conversation"),
    _event("completed", sid="another-session"),
    _event("completed", item_status="in_progress"),
    _event("completed", before_items=-1),
    _event("completed", latency_ms=-1),
    _event("completed", latency_ms=True),
    _event("completed", latency_ms="1000"),
    _event("completed", latency_ms=1.5),
    _event("completed", phase="mid_turn", trigger="automatic"),
    _event("completed", summary="removed field"),
    _event("failed", retryable="true"),
])
async def test_manual_compaction_rejects_invalid_or_unrelated_events(payload) -> None:
    with _compact_http([payload]) as exchange:
        with pytest.raises(ValueError):
            await _collect()

    assert exchange.response.is_closed
    assert exchange.client.is_closed


@pytest.mark.anyio
@pytest.mark.parametrize("field", ["turn_id", "item_id"])
async def test_manual_compaction_rejects_switching_operation_identity(field: str) -> None:
    with _compact_http([
        _event("started"),
        _event("completed", **{field: "another-operation"}),
    ]) as exchange:
        with pytest.raises(ValueError, match="current operation"):
            await _collect()

    assert exchange.response.is_closed
    assert exchange.client.is_closed
