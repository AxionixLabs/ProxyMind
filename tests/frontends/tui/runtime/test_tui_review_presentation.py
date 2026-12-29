# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import Mock

from metadata import const
from agent.application.views.builders.review import build_review_failed_view
from frontends.tui.adapters.application import TuiApplicationSink
from frontends.tui.core.render import fragments_text
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.core.styles import (
    FAILURE_STYLE,
    prompt_style,
)
from frontends.tui.session.title import project_session_title_update
from frontends.tui.session.turn import emit_tui_interrupt_notice
from protocol.schema.stream_events import SessionTitleUpdatedEvent
from tests.fixtures import public_identifiers as published


def test_review_failure_title_and_interrupt_keep_layout_order() -> None:
    runtime = TuiRuntime()
    application = TuiApplicationSink(runtime)
    host = SimpleNamespace(
        conversation=SimpleNamespace(update_title=Mock(return_value=True)),
        frontend=SimpleNamespace(application=application),
    )
    title_event = SessionTitleUpdatedEvent(
        type="session.title.updated",
        proto="runtime.v1",
        cid="cid_review",
        sid="sid_review",
        turn_id="turn_review",
        event_seq=2,
        title="Review current changes",
    )

    assert project_session_title_update(host, title_event)
    application._emit_active(application.pending_views.pop())
    application._emit_active(build_review_failed_view("Review failed."))
    emit_tui_interrupt_notice(application)
    application._emit_active(application.pending_views.pop())

    blocks = runtime.document.blocks
    texts = [
        fragments_text(block.display_block.fragments)
        for block in blocks
    ]
    assert texts == [
        "• Session renamed to Review current changes. To resume this session "
        f"run {published.RESUME}, then select Review current changes (sid_review)",
        "■ Review failed.",
        f"■ Conversation interrupted · Tell {const.APP_DESC} what to do differently.",
    ]
    assert [block.gap_before for block in blocks] == [0, 1, 1]
    assert [block.kind for block in blocks] == ["system", "notice", "notice"]
    assert blocks[2].display_block.fragments[0][0] == prompt_style(FAILURE_STYLE)
