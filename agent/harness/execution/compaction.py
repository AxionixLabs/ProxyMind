# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import typing
from dataclasses import (
    asdict,
    replace,
)

from agent.application.turns.compact_result import (
    CompactEvent,
    CompactResult,
)
from agent.domain.hooks import (
    CompactTriggerReason,
    CompactTriggerSource,
)
from agent.ports import (
    CompactProgress,
    CompactionClientPort,
    CompactionSessionPort,
)
from agent.protocol import ContextUsageRecord
from observability import (
    observe,
    observe_exception
)

async def compact_conversation(
    session: CompactionSessionPort,
    client: CompactionClientPort,
    *,
    pref_config: dict[str, typing.Any],
    source: str,
    trigger: CompactTriggerReason = "manual",
    trigger_source: CompactTriggerSource = "client",
    on_progress: CompactProgress | None = None
) -> CompactResult:
    """请求内核压缩当前会话并记录结果。"""
    metadata = dict(session.snapshot())
    transcript_path = session.transcript_path_for_session(metadata["sid"])

    result = CompactResult(
        outcome="failed",
        message="Context compaction failed. Please try again.",
        summary="Context compaction failed. Please try again.",
        transcript_path=transcript_path,
        trigger=trigger,
        trigger_source=trigger_source,
    )

    attempted: bool = False
    observed: CompactEvent | None = None

    transcript = session.transcript_factory(
        transcript_path,
        session_id=metadata["sid"],
    )
    transcript.open()

    observe(
        "compact.start",
        cid=metadata["cid"],
        sid=metadata["sid"],
        trigger=trigger,
    )

    try:
        attempted = True

        async with contextlib.aclosing(client.stream(
            cid=metadata["cid"],
            sid=metadata["sid"],
            pref_config=pref_config,
        )) as events:
            async for event in events:
                if isinstance(event, ContextUsageRecord):
                    session.record_context_usage(event)
                    continue
                observed = event
                session.record_compaction(event)
                if event.status == "started":
                    transcript.append("context.compaction.started", actor="system", payload=asdict(event))
                    if on_progress is not None:
                        on_progress(event)
                    observe("compact.kernel.started")
                    continue

                if event.status == "unknown":
                    result = replace(result, outcome="unknown", message=event.message, summary=event.message, event=event)
                    break

                if event.status == "failed":
                    result = CompactResult(
                        outcome="failed",
                        message=(
                            event.message
                            or "Context compaction failed. Please try again."
                        ),
                        event=event,
                        summary=event.message,
                        result_source="server" if event.item_id else "fallback",
                        transcript_path=transcript_path,
                        trigger=trigger,
                        trigger_source=trigger_source,
                    )
                    observe(
                        "compact.failed",
                        level="ERROR",
                        reason=event.message or "kernel_failed",
                    )
                    break

                if event.status == "completed":
                    result = CompactResult(
                        outcome="completed",
                        message=event.message or "Context compacted.",
                        event=event,
                        summary=(
                            event.message
                            or "Context compacted."
                        ),
                        transcript_path=transcript_path,
                        trigger=trigger,
                        trigger_source=trigger_source,
                        result_source="server",
                    )
                    observe(
                        "compact.complete",
                        before_items=result.before_items,
                        after_items=result.after_items,
                    )
                    break
            else:
                unknown = replace(
                    observed or CompactEvent(status="unknown"), status="unknown",
                    message="Lost contact with context compaction; outcome unknown.",
                )
                result = replace(result, outcome="unknown", message=unknown.message, summary=unknown.message, event=unknown)
                observe(
                    "compact.failed",
                    level="ERROR",
                    reason="missing_terminal_event",
                )

    except asyncio.CancelledError:
        if result.outcome != "completed":
            message = (
                "Context compaction cancelled before submission." if not attempted
                else "Stopped waiting for context compaction; outcome unknown."
            )
            stopped = replace(observed or CompactEvent(status="unknown"), status="unknown", message=message)
            result = replace(result, outcome="unknown", message=message, summary=message, event=stopped)
            if not attempted and on_progress is not None:
                on_progress(stopped)
        observe("compact.observation_stopped", level="WARNING")
        raise

    except Exception as error:
        message = str(error).strip()
        detail = (
            f": {type(error).__name__}: {message}"
            if message
            else f": {type(error).__name__}"
        )
        result = CompactResult(
            outcome="unknown" if attempted else "failed",
            message="Context compaction observation failed; outcome unknown." if attempted else f"Context compaction failed{detail}",
            summary="Context compaction observation failed; outcome unknown." if attempted else f"Context compaction failed{detail}",
            transcript_path=transcript_path,
            trigger=trigger,
            trigger_source=trigger_source,
        )
        observe_exception("compact.failed", error)

    finally:
        try:
            if attempted:
                transcript.append(
                    (
                        "context.compacted"
                        if result.outcome == "completed"
                        else "context.compaction.observation_stopped" if result.outcome == "unknown"
                        else "context.compaction.failed"
                    ),
                    actor="system",
                    payload={
                        **(asdict(result.event) if result.event is not None else {}),
                        "outcome": result.outcome,
                        "trigger": trigger,
                        "before_items": result.before_items,
                        "after_items": result.after_items,
                        "summary": result.summary,
                    },
                )
                if on_progress is not None and result.event is not None:
                    on_progress(result.event)
        finally:
            transcript.close()

    return result


if __name__ == '__main__':
    pass
