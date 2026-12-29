from dataclasses import (
    FrozenInstanceError,
    replace,
)

import pytest

from agent.application.views.context_usage import context_remaining_percent
from tests.agent.usage_fixture import record


def test_context_usage_is_immutable(record):
    assert record.last_total_tokens == 20_000
    assert record.total_token_usage.total_tokens == 250_000
    assert context_remaining_percent(record) == 91
    with pytest.raises(FrozenInstanceError):
        record.model_context_window = 1


@pytest.mark.parametrize("value", [True, False, 2.0, "100000", -1, 0, 1, {}, []])
def test_context_usage_rejects_invalid_window(record, value):
    with pytest.raises(ValueError, match="context window"):
        replace(record, model_context_window=value)


@pytest.mark.parametrize("changes", [
    {"usage_source": "unknown"}, {"last_total_tokens": None}, {"last_total_tokens": -1},
    {"usage_source": "guessed"}, {"usage_source": None}, {"model": None}, {"route": ""},
    {"model": "   "}, {"event_seq": True}, {"event_seq": None},
])
def test_context_usage_rejects_inconsistent_fields(record, changes):
    with pytest.raises(ValueError):
        replace(record, **changes)


def test_context_usage_preserves_unknown_and_session_scope(record):
    unknown = replace(record, turn_id="", usage_source="unknown", last_total_tokens=None, total_token_usage=None)
    assert unknown.turn_id == ""
    assert unknown.last_total_tokens is None
    assert unknown.total_token_usage is None
