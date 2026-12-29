# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from agent.ports.presentation import (
    ApplicationView,
    StyledBlock,
    TextSpan,
    TextStyle,
)


def build_review_failed_view(message: str) -> ApplicationView:
    """构建 Review 失败终态展示。"""
    text = str(message or "Review failed.").strip() or "Review failed."
    return ApplicationView(
        type="review.failed",
        renderable=StyledBlock(
            plain_text=f"■ {text}",
            spans=(
                TextSpan("■ ", TextStyle(bold=True)),
                TextSpan(text, TextStyle()),
            ),
            preserve_spans=True,
        ),
    )


if __name__ == '__main__':
    pass
