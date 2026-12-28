# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from agent.application.views.builders.compaction import build_context_compaction_view
from agent.application.views.contracts import PresentationSink
from agent.ports.transcript import TranscriptSink
from protocol.schema.stream_events import ContextCompactionEvent


async def handle_lifecycle_event(
    event: ContextCompactionEvent,
    *,
    presentation: PresentationSink,
    transcript: TranscriptSink,
) -> bool:
    """投影内核自动压缩进度，仅在终态写入不含摘要正文的历史记录。"""
    view = build_context_compaction_view(event)
    if view.status != "in_progress":
        transcript.append(
            "context.compacted" if view.status == "completed" else "context.compaction.failed",
            actor="system",
            payload={
                "item_id": view.item_id,
                "event_seq": view.event_seq,
                "presentation_epoch": view.presentation_epoch,
                "phase": view.phase,
                "trigger": view.trigger,
                "reason": view.reason,
                "error_type": view.error_type,
                "retryable": view.retryable,
                "before_items": view.before_items,
                "after_items": view.after_items,
                "before_chars": view.before_chars,
                "after_chars": view.after_chars,
                "dropped_items": view.dropped_items,
                "reduction_ratio": view.reduction_ratio,
                "latency_ms": view.latency_ms,
                "replacement_version": view.replacement_version,
            },
        )
    await presentation.emit(view)
    return True


if __name__ == '__main__':
    pass
