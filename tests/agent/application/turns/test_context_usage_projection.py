import json
from dataclasses import replace
from pathlib import Path

import pytest

from agent.adapters.protocol.context_usage import context_usage_record
from agent.application.turns.context_usage import ContextUsageProjection
from agent.application.views.context_usage import context_remaining_percent
from protocol.schema.stream_events import (
    ContextUsageUpdatedEvent,
    parse_stream_event,
)


@pytest.fixture
def record(fixtures_root: Path):
    fixture = json.loads((
        fixtures_root / "protocol/context_usage.json"
    ).read_text(encoding="utf-8"))
    event = parse_stream_event(fixture["event"])
    assert isinstance(event, ContextUsageUpdatedEvent)
    return context_usage_record(event)


def test_percentage_uses_independent_contract_examples(record, fixtures_root: Path) -> None:
    fixture = json.loads((
        fixtures_root / "protocol/context_usage.json"
    ).read_text(encoding="utf-8"))
    for window, used, expected in fixture["percentage_examples"]:
        assert context_remaining_percent(replace(
            record, model_context_window=window, last_total_tokens=used,
        )) == expected
    assert context_remaining_percent(replace(record, total_token_usage=None)) == 91
    assert context_remaining_percent(replace(
        record, last_total_tokens=None, usage_source="unknown",
    )) is None


def test_projection_replaces_whole_snapshots_and_isolates_sessions(record) -> None:
    projection = ContextUsageProjection()
    projection.activate(record.cid, record.sid, initial=True)
    assert projection.view.status == "initial"
    projection.mark_started()
    assert projection.view.status == "unknown"
    assert projection.apply(record)
    assert not projection.apply(record)
    assert not projection.apply(replace(record, event_seq=10, last_total_tokens=1))
    assert not projection.apply(replace(record, cid="other", event_seq=99))
    assert not projection.apply(replace(record, sid="review", event_seq=99))
    changed_model = replace(record, event_seq=13, model="small-model", model_context_window=20_000)
    assert projection.apply(changed_model)
    assert projection.view.record == changed_model
    assert context_remaining_percent(projection.view.record) == 0
    projection.activate(record.cid, "fork", initial=False)
    assert projection.view.status == "unknown"
    assert projection.view.record is None


def test_restore_publishes_once_and_rejects_other_session(record) -> None:
    projection = ContextUsageProjection()
    views = []
    unsubscribe = projection.subscribe(views.append)
    projection.activate(record.cid, record.sid, initial=False, record=record)
    assert [view.status for view in views] == ["initial", "known"]
    with pytest.raises(ValueError, match="resumed session"):
        projection.activate(record.cid, "other", initial=False, record=record)
    assert projection.view.record == record
    unsubscribe()
    unsubscribe()
    projection.close()
    assert len(views) == 2


def test_unknown_update_replaces_previously_known_usage(record) -> None:
    projection = ContextUsageProjection()
    projection.activate(record.cid, record.sid, initial=True)
    projection.apply(record)
    projection.apply(replace(record, event_seq=13, last_total_tokens=None, usage_source="unknown"))
    assert projection.view.status == "unknown"
