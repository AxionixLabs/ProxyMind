# -*- coding: utf-8 -*-

import pytest

from agent.application.views.builders.review import build_review_failed_view
from agent.ports.presentation import StyledBlock


@pytest.mark.parametrize("message, expected", [("   ", "Review failed."), (" Failed to load ", "Failed to load")])
def test_review_failure_preserves_styled_text(message, expected):
    view = build_review_failed_view(message)
    assert view.type == "review.failed"
    assert isinstance(view.renderable, StyledBlock)
    assert view.renderable.plain_text == f"■ {expected}"
    assert view.renderable.plain_text == "".join(span.text for span in view.renderable.spans)
