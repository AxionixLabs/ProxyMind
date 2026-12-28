# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import typing
from dataclasses import (
    asdict,
    replace,
)

from agent.application.hooks.context import HookExecutionContext
from agent.application.turns.compact_result import (
    CompactEvent,
    CompactResult,
)
from agent.application.turns.context import AgentContext
from agent.domain.hooks import (
    CompactTriggerReason,
    CompactTriggerSource,
)
from agent.harness.hooks.compaction import (
    CompactHookBlockedError,
    CompactHookEvents
)
from agent.harness.hooks.scope import resolve_execution_hook_scope
from agent.harness.hooks.turn_lifecycle import TurnHookEvents
from agent.ports import (
    CompactProgress,
    CompactionClientPort,
    CompactionSessionPort,
    HookExecutionScopePort,
)
from agent.protocol import ContextUsageRecord
from observability import (
    observe,
    observe_exception
)

if typing.TYPE_CHECKING:
    from agent.application.hooks.models import HookDecision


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
    """执行当前会话的上下文压缩及其生命周期 Hook。"""
    metadata = dict(session.snapshot())
    transcript_path = session.transcript_path_for_session(metadata["sid"])

    context = _hook_context(
        session,
        metadata=metadata,
        pref_config=pref_config,
        source=source,
        transcript_path=transcript_path,
    )

    scope = resolve_execution_hook_scope(session.hook_scope_provider, context)

    hook_events = CompactHookEvents(scope)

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
        await hook_events.begin(
            trigger,
            trigger_source=trigger_source,
        )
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
                    observe("compact.remote.started")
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
                        reason=event.message or "remote_failed",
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
                    message="Lost contact with context compaction; remote outcome unknown.",
                )
                result = replace(result, outcome="unknown", message=unknown.message, summary=unknown.message, event=unknown)
                observe(
                    "compact.failed",
                    level="ERROR",
                    reason="missing_terminal_event",
                )

    except CompactHookBlockedError as error:
        result = CompactResult(
            outcome="failed",
            message=f"Context compaction blocked: {error}",
            summary=f"Context compaction blocked: {error}",
            transcript_path=transcript_path,
            trigger=trigger,
            trigger_source=trigger_source,
        )
        observe(
            "compact.hook_blocked",
            level="WARNING",
            trigger=trigger,
        )

    except asyncio.CancelledError:
        if result.outcome != "completed":
            message = (
                "Context compaction cancelled before submission." if not attempted
                else "Stopped waiting for context compaction; server continues." if observed is not None and observed.item_id
                else "Stopped waiting for context compaction; remote outcome unknown."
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
            message="Context compaction observation failed; remote outcome unknown." if attempted else f"Context compaction failed{detail}",
            summary="Context compaction observation failed; remote outcome unknown." if attempted else f"Context compaction failed{detail}",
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
                if result.outcome == "completed":
                    try:
                        post_decision = await session.await_cleanup(
                            hook_events.post_compact(
                                trigger=trigger,
                                trigger_source=trigger_source,
                                result_source=result.result_source,
                                outcome=result.outcome,
                                message=result.message,
                                summary=result.summary,
                                transcript_path=result.transcript_path,
                                before_items=result.before_items,
                                after_items=result.after_items,
                            )
                        )
                    except Exception as error:
                        observe_exception(
                            "hooks.post_compact.failed",
                            error,
                            level="WARNING",
                        )
                    else:
                        result = _apply_post_compact_decision(
                            result,
                            post_decision,
                        )

                    if result.ok:
                        result = await _run_compact_session_start(
                            session,
                            scope,
                            result,
                        )
        finally:
            transcript.close()

    return result


def _apply_post_compact_decision(
    result: CompactResult,
    decision: "HookDecision"
) -> CompactResult:
    """把压缩后 Hook 的控制结果应用到稳定返回值。"""
    message = result.continuation_message

    if not decision.allowed:
        reason = decision.reason or "continuation denied by hook"
        message = f"Post-compact continuation blocked: {reason}"

    return replace(
        result,
        continuation_message=message,
        continue_execution=result.continue_execution and decision.allowed,
    )


async def _run_compact_session_start(
    session: CompactionSessionPort,
    scope: HookExecutionScopePort,
    result: CompactResult
) -> CompactResult:
    """在成功压缩后分发压缩来源的会话启动事件。"""
    try:
        decision = await session.await_cleanup(
            TurnHookEvents(scope).session_start(source="compact")
        )
    except Exception as error:
        observe_exception(
            "hooks.compact_session_start.failed",
            error,
            level="WARNING",
        )
        return result

    if decision.additional_context:
        session.queue_turn_context(decision.additional_context)

    if decision.allowed:
        return result

    reason = decision.reason or "continuation denied by hook"
    return replace(
        result,
        continuation_message=f"Compact session start blocked: {reason}",
        continue_execution=False,
    )


def _hook_context(
    session: CompactionSessionPort,
    *,
    metadata: dict[str, str],
    pref_config: dict[str, typing.Any],
    source: str,
    transcript_path: str
) -> HookExecutionContext:
    """从压缩操作创建生命周期 Hook 公共上下文。"""
    agent = AgentContext.root(metadata["sid"])
    primary = pref_config.get("primary")
    model = (
        str(primary.get("model") or "").strip()
        if isinstance(primary, dict)
        else ""
    )
    permissions = session.permissions

    return HookExecutionContext(
        session_id=agent.root_session_id,
        conversation_id=metadata["cid"],
        cwd=session.workspace_root,
        model=model,
        source=str(source or "").strip(),
        sandbox_mode=permissions.sandbox_mode,
        permission_mode=permissions.approval_policy,
        agent_id=agent.agent_id,
        agent_type=agent.agent_type,
        agent_depth=agent.depth,
        parent_agent_id=agent.parent_agent_id,
        root_session_id=agent.root_session_id,
        transcript_path=transcript_path or None,
    )


if __name__ == '__main__':
    pass
