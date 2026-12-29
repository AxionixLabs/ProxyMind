# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import typing
from dataclasses import (
    dataclass,
    field,
    replace,
)

from agent.adapters.protocol.activity_events import (
    TurnActivityProjector,
    normalize_turn_terminal_status,
)
from agent.adapters.protocol.native_agents import verified_child_reply
from agent.adapters.protocol.native_callbacks import (
    HostCallbacks,
    Payload,
    host_tools,
    host_catalog,
)
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_extensions import (
    project_servers,
    verify_hooks,
    with_mcp_environment,
)
from agent.adapters.protocol.native_history import recent_turns
from agent.adapters.protocol.native_sessions import (
    NativeSessions,
    ThreadBinding,
    connect_thread,
)
from agent.adapters.protocol.turn_setup import (
    prepare_stream_turn,
    review_target,
    turn_inputs,
)
from agent.application.config.settings import (
    AgentSettings,
    FeatureSettings,
)
from agent.application.tools.execution import ToolExecutionAdapter
from agent.application.turns.compact_result import CompactEvent
from agent.application.turns.execution import (
    TurnExecution,
)
from agent.application.turns.lifecycle import handle_lifecycle_event
from agent.application.turns.run_result import RunResult
from agent.application.turns.transcript import (
    record_turn_finished,
    record_turn_started,
)
from agent.application.views.builders.lifecycle import build_failure_view
from agent.application.views.builders.plan import build_plan_update_view
from agent.application.views.builders.run import (
    build_run_completed_view,
    build_run_started_view,
)
from agent.application.views.builders.tools import (
    build_generic_tool_result_view,
    build_native_tool_result_view,
    build_tool_start_view,
)
from agent.application.views.progress import ProgressView
from agent.application.views.hooks import (
    HookOutputView,
    HookRunView,
)
from agent.application.views.plan import PlanUpdateView
from agent.harness.tools.client_calls import ClientToolCallRunner
from agent.ports import (
    EffectJournalFactory,
    McpSessionPort,
    OutputSession,
    OutputSessionFactory,
    TurnInputEventHandler,
)
from agent.ports.content import (
    AssistantSegmentCompleted,
    AssistantTextDelta,
    ResponseIdentity,
)
from agent.ports.conversation import ConversationHistoryPort
from agent.ports.mcp_elicitation import McpElicitationHandler
from agent.ports.transcript import TranscriptSink
from agent.protocol.context_usage import (
    ContextUsageRecord,
    SessionTokenUsageRecord,
)
from agent.protocol.commands import SteerTurnInput
from agent.protocol import ReviewIntent
from agent.protocol.items import (
    AssistantTextPhase,
    select_reply,
)
from agent.protocol.json_value import (
    ThawedJsonValue,
    freeze_json,
    thaw_object,
)
from protocol.schema.stream_events import (
    ContextCompactionEvent,
    MarkerEvent,
    TurnInputAcceptedEvent,
)

if typing.TYPE_CHECKING:
    from agent_runtime import AsyncAgentRuntimeClient
    from agent_runtime.generated.v2_all import (
        ContextCompactionThreadItem,
        HookRunSummary,
        ThreadItem,
        Turn,
    )


def _compaction_latency(item: ContextCompactionThreadItem) -> int | None:
    """仅在内核提供起止时间时计算压缩耗时。"""
    if item.started_at_ms is None or item.completed_at_ms is None:
        return None
    return max(0, item.completed_at_ms - item.started_at_ms)


@dataclass(slots=True)
class NativeOutput:
    """把内核的消息和终态投递到当前前端与本地转录。"""

    output: OutputSession
    transcript: TranscriptSink
    identity: ResponseIdentity
    segments: dict[str, str]
    usage: dict[str, int]
    activity: TurnActivityProjector
    buffered: set[str]
    total: SessionTokenUsageRecord | None = None
    window: int | None = None
    input_event: TurnInputEventHandler | None = None
    compactions: dict[str, bool] = field(default_factory=dict)
    compaction_seq: int = 0
    submission_result: RunResult | None = None
    tool_starts: set[str] = field(default_factory=set)
    tool_results: set[str] = field(default_factory=set)
    host: HostCallbacks | None = None
    last_plan: PlanUpdateView | None = None
    proposed_plans: set[str] = field(default_factory=set)
    review_summary: tuple[str, str] | None = None
    source_thread: tuple[str, AsyncAgentRuntimeClient] | None = None
    hook_runs: dict[str, bool] = field(default_factory=dict)

    phases: dict[str, AssistantTextPhase] = field(default_factory=dict)
    progress: dict[tuple[str, str], tuple[float, str]] = field(default_factory=dict)

    async def project_progress(self, item_id: str, name: str, delta: str) -> None:
        """限频展示最近的可打印片段，完整结果只由条目终态写入转录。"""
        if item_id in self.tool_results:
            return
        text = "".join(c for c in delta[-512:] if c.isprintable() or c in "\n\t").strip()
        if not text:
            return
        key = (item_id, name)
        now = asyncio.get_running_loop().time()
        previous = self.progress.get(key)
        if previous and (now - previous[0] < 0.25 or previous[1] == text):
            return
        self.progress[key] = (now, text)
        await self.output.presentation.emit(ProgressView(text, "tool", name, item_id))

    async def project_hook(self, run: HookRunSummary, *, completed: bool) -> None:
        """按内核运行标识合并 Hook 通知，只投影用户可见信息。"""
        if self.hook_runs.get(run.id) or (not completed and run.id in self.hook_runs):
            return
        self.hook_runs[run.id] = completed
        identity = f"kernel:{run.id}"
        event = run.event_name.value
        await self.output.presentation.emit(HookRunView(
            id=identity, hook_key=identity, event=event[0].upper() + event[1:],
            phase="completed" if completed else "started", status=run.status.value,
            status_message=run.status_message or "", duration_ms=run.duration_ms,
            entries=tuple(
                HookOutputView(entry.kind.value, entry.text)
                for entry in run.entries if entry.kind.value != "context"
            ),
            handler_type=run.handler_type.name, execution_mode=run.execution_mode.value,
            scope=run.scope.value, source="kernel", display_order=run.display_order,
        ))

    async def project_plan(self, data: Payload, *, item_id: str | None = None) -> None:
        """保留步骤状态变化与完整计划正文，合并重复通知和终态重放。"""
        view = build_plan_update_view(data)
        if view is None:
            return
        if item_id is not None:
            if item_id in self.proposed_plans:
                return
            self.proposed_plans.add(item_id)
        elif self.last_plan == view:
            return
        else:
            self.last_plan = view
        self.transcript.append("plan.updated", actor="assistant", payload=dict(data))
        await self.output.presentation.emit(view)

    async def project_item(self, event: ThreadItem, *, completed: bool) -> None:
        """按内核条目标识向前端和转录投影压缩进度及工具结果。"""
        from agent_runtime.generated.v2_all import (
            CollabAgentToolCallThreadItem,
            CommandExecutionThreadItem,
            ContextCompactionThreadItem,
            DynamicToolCallThreadItem,
            ExitedReviewModeThreadItem,
            FileChangeThreadItem,
            InputTextDynamicToolCallOutputContentItem,
            McpToolCallThreadItem,
            PlanThreadItem,
            SubAgentActivityThreadItem,
        )

        item = event.root
        if isinstance(item, ExitedReviewModeThreadItem):
            if completed and item.review:
                self.review_summary = (item.id, item.review)
            return
        if isinstance(item, PlanThreadItem):
            if completed and item.text.strip():
                await self.project_plan({"explanation": item.text, "plan": [], "item_id": item.id}, item_id=item.id)
            return
        if isinstance(item, ContextCompactionThreadItem):
            if self.compactions.get(item.id) or (not completed and item.id in self.compactions):
                return
            self.compactions[item.id] = completed
            self.compaction_seq += 1
            context = self.output.context
            change = ContextCompactionEvent(
                type="context.compaction.completed" if completed else "context.compaction.started",
                cid=context.cid, sid=context.sid, turn_id=context.turn_id,
                event_seq=self.compaction_seq, item_id=item.id, item_kind="context_compaction",
                item_status="completed" if completed else "in_progress",
                phase="mid_turn" if self.tool_starts or self.buffered else "pre_turn",
                trigger="automatic", reason="context_limit", latency_ms=_compaction_latency(item),
            )
            await self.activity.context_compaction(change)
            await handle_lifecycle_event(change, presentation=self.output.presentation, transcript=self.transcript)
            return
        arguments: Payload = {}
        data: Payload = {}
        text = ""
        duration = None
        if isinstance(item, CommandExecutionThreadItem):
            name = "exec_command"
            arguments = {"cmd": item.command, "workdir": str(item.cwd)}
            duration = item.duration_ms
            text = item.aggregated_output or ""
            data = {"output": text, "exit_code": item.exit_code}
        elif isinstance(item, SubAgentActivityThreadItem):
            name, agent_status = {
                "started": ("spawn_agent", "running"),
                "interacted": ("agent_interaction", "interacted"),
                "interrupted": ("interrupt_agent", "interrupted"),
                "completed": ("agent_completed", "completed"),
            }[item.kind.value]
            arguments = {"targets": [item.agent_thread_id], "task_name": item.agent_path}
            if item.model:
                arguments["model"] = item.model
            state: Payload = {"status": agent_status, "path": item.agent_path}
            data = {"agents": {item.agent_thread_id: state}}
            text = f"{item.agent_path} · {agent_status}"
            if completed and agent_status == "completed" and item.id not in self.tool_results:
                reply = await verified_child_reply(self.source_thread, item.agent_thread_id, item.agent_turn_id)
                if reply:
                    state["message"] = reply
                    text += f"\n{reply}"
        elif isinstance(item, CollabAgentToolCallThreadItem):
            name = "wait_agent" if item.tool.name == "wait" else item.tool.name
            arguments = {"targets": list(item.receiver_thread_ids)}
            if item.prompt:
                arguments["message"] = item.prompt
            if item.model:
                arguments["model"] = item.model
            data = {
                "sender_thread_id": item.sender_thread_id,
                "agents": {
                    tid: {"status": state.status.value, "message": state.message}
                    for tid, state in item.agents_states.items()
                },
            }
            text = "\n".join(
                f"{tid} · {state.status.value}" + (f"\n{state.message}" if state.message else "")
                for tid, state in item.agents_states.items()
            ) or "\n".join(item.receiver_thread_ids)
            if item.started_at_ms is not None and item.completed_at_ms is not None:
                duration = max(0, item.completed_at_ms - item.started_at_ms)
        elif isinstance(item, FileChangeThreadItem):
            # 内核只提供差异，不能用它构造要求完整文件原文的宿主补丁预览。
            name = "file_change"
            arguments = {"paths": [change.path for change in item.changes]}
            text = "\n".join(f"{change.path}\n{change.diff}" for change in item.changes)
        elif isinstance(item, (DynamicToolCallThreadItem, McpToolCallThreadItem)):
            name = f"mcp__{item.server}__{item.tool}" if isinstance(item, McpToolCallThreadItem) else item.tool
            duration = item.duration_ms
            if isinstance(item.arguments, dict):
                arguments = thaw_object(freeze_json(item.arguments, field_name="arguments"), field_name="arguments")
            if isinstance(item, DynamicToolCallThreadItem):
                if self.host is not None:
                    name = self.host.display_name(name)
                text = "\n".join(
                    part.root.text for part in item.content_items or ()
                    if isinstance(part.root, InputTextDynamicToolCallOutputContentItem)
                )
            elif item.error:
                text = item.error.message
            elif item.result:
                text = "\n".join(
                    block["text"] for block in item.result.content
                    if isinstance(block, dict) and isinstance(block.get("text"), str)
                )
        else:
            return
        if item.id in self.tool_results:
            return
        payload: Payload = {"name": name, "arguments": arguments, "call_id": item.id}
        if item.id not in self.tool_starts:
            self.tool_starts.add(item.id)
            await self.activity.tool_started(item.id, "builtin", name=name)
            self.transcript.append("tool.started", actor="tool", payload=dict(payload))
            await self.output.presentation.emit(build_tool_start_view(name, arguments, call_id=item.id))
        if not completed:
            return
        self.tool_results.add(item.id)
        status = "completed" if isinstance(item, SubAgentActivityThreadItem) else item.status.value
        ok = status == "completed"
        if isinstance(item, DynamicToolCallThreadItem) and item.success is False:
            ok = False
        if isinstance(item, CommandExecutionThreadItem) and item.exit_code not in (None, 0):
            ok = False
        payload.update({
            "ok": ok, "status": status, "duration_ms": duration,
            "result": {"ok": ok, "text": text, "data": data, "attachments": []},
        })
        self.transcript.append("tool.completed" if ok else "tool.failed", actor="tool", payload=payload)
        if isinstance(item, CommandExecutionThreadItem):
            view = build_native_tool_result_view(
                name, arguments, ok=ok, data=data, cost_ms=duration, call_id=item.id, text=text,
            )
        else:
            view = build_generic_tool_result_view(
                name, text, ok=ok, call_id=item.id, arguments=arguments,
                status="declined" if status == "declined" else None,
            )
        await self.output.presentation.emit(view)
        await self.activity.tool_completed_and_wait(item.id, "builtin", name=name)

    async def buffer(self, item_id: str) -> None:
        """正文上屏前先向当前终端表面登记消息身份。"""
        if item_id not in self.buffered:
            await self.activity.assistant_buffered(self.identity, item_id)
            self.buffered.add(item_id)

    async def finish_item(self, item_id: str, text: str) -> None:
        """按消息标识去重，兼容只有完整正文的服务。"""
        if item_id in self.segments:
            return
        await self.buffer(item_id)
        self.segments[item_id] = text
        phase = self.phases.get(item_id)
        await self.output.content.emit(AssistantSegmentCompleted(
            self.identity, final_text=text, item_id=item_id, phase=phase,
        ))
        await self.activity.assistant_settled(self.identity, item_id)
        payload: Payload = {"content": text, "item_id": item_id}
        if phase is not None:
            payload["phase"] = phase
        self.transcript.append("message.created", actor="assistant", payload=payload)

    async def finish(self, turn: Turn | None) -> RunResult:
        """只采纳已确认的终态，未知结果留待对账。"""
        from agent_runtime.generated.v2_all import (
            AgentMessageThreadItem,
            CollabAgentToolCallThreadItem,
            CommandExecutionThreadItem,
            DynamicToolCallThreadItem,
            ExitedReviewModeThreadItem,
            FileChangeThreadItem,
            McpToolCallThreadItem,
            PlanThreadItem,
            SubAgentActivityThreadItem,
        )

        if turn is None or turn.status.value == "inProgress":
            return RunResult(status="reconciliation_required", error="内核尚未确认执行结果，已阻止重复提交")
        for item in turn.items:
            if isinstance(item.root, AgentMessageThreadItem):
                if item.root.phase is not None:
                    self.phases[item.root.id] = item.root.phase.value
                await self.finish_item(item.root.id, item.root.text)
            elif isinstance(item.root, (PlanThreadItem, SubAgentActivityThreadItem, ExitedReviewModeThreadItem)):
                await self.project_item(item, completed=True)
            elif isinstance(item.root, (
                CollabAgentToolCallThreadItem, CommandExecutionThreadItem, DynamicToolCallThreadItem,
                FileChangeThreadItem, McpToolCallThreadItem,
            )) and item.root.status.value != "inProgress":
                await self.project_item(item, completed=True)
        text = select_reply((message, self.phases.get(key)) for key, message in self.segments.items())
        if self.review_summary is not None:
            review_id, text = self.review_summary
            if text not in self.segments.values():
                self.phases[review_id] = "final_answer"
                await self.finish_item(review_id, text)
        return RunResult(
            status="completed" if turn.status.value == "completed" else "interrupted" if turn.status.value == "interrupted" else "failed",
            assistant_text=text, usage=self.usage,
            error=turn.error.message if turn.error else None, response_id=turn.id,
        )

    async def stream(self, client: AsyncAgentRuntimeClient, turn_id: str) -> RunResult:
        """订阅当前轮次的增量和完成事件。"""
        from agent_runtime.generated.v2_all import (
            AgentMessageDeltaNotification,
            AgentMessageThreadItem,
            CommandExecutionOutputDeltaNotification,
            FileChangeOutputDeltaNotification,
            FileChangeThreadItem,
            HookCompletedNotification,
            HookStartedNotification,
            ItemCompletedNotification,
            ItemStartedNotification,
            McpToolCallProgressNotification,
            PlanDeltaNotification,
            ThreadTokenUsageUpdatedNotification,
            TurnDiffUpdatedNotification,
            TurnCompletedNotification,
            TurnPlanUpdatedNotification,
        )

        while True:
            event = (await client.next_turn_notification(turn_id)).payload
            if isinstance(event, (
                CommandExecutionOutputDeltaNotification, FileChangeOutputDeltaNotification,
                McpToolCallProgressNotification, PlanDeltaNotification, TurnDiffUpdatedNotification,
            )):
                if event.turn_id != turn_id or (self.source_thread and event.thread_id != self.source_thread[0]):
                    continue
                if isinstance(event, McpToolCallProgressNotification):
                    await self.project_progress(event.item_id, "mcp", event.message)
                elif isinstance(event, TurnDiffUpdatedNotification):
                    await self.project_progress(f"diff-{turn_id}", "diff", event.diff)
                elif isinstance(event, CommandExecutionOutputDeltaNotification):
                    await self.project_progress(event.item_id, "exec_command", event.delta)
                elif isinstance(event, FileChangeOutputDeltaNotification):
                    await self.project_progress(event.item_id, "file_change", event.delta)
                else:
                    await self.project_progress(event.item_id, "plan", event.delta)
            elif isinstance(event, AgentMessageDeltaNotification):
                await self.buffer(event.item_id)
                await self.output.content.emit(AssistantTextDelta(
                    event.delta, self.identity, item_id=event.item_id, phase=self.phases.get(event.item_id),
                ))
            elif isinstance(event, (ItemStartedNotification, ItemCompletedNotification)):
                item = event.item.root
                if isinstance(item, AgentMessageThreadItem):
                    if item.phase is not None:
                        self.phases[item.id] = item.phase.value
                    if isinstance(event, ItemCompletedNotification):
                        await self.finish_item(item.id, item.text)
                    continue
                completed = isinstance(event, ItemCompletedNotification)
                if isinstance(item, FileChangeThreadItem) and self.host is not None:
                    await self.host.file_change(event.thread_id, event.turn_id, item, completed=completed)
                await self.project_item(event.item, completed=completed)
            elif isinstance(event, (HookStartedNotification, HookCompletedNotification)):
                if (
                    event.turn_id == turn_id and self.source_thread is not None
                    and event.thread_id == self.source_thread[0]
                ):
                    await self.project_hook(event.run, completed=isinstance(event, HookCompletedNotification))
            elif isinstance(event, TurnPlanUpdatedNotification):
                await self.project_plan({
                    "explanation": event.explanation or "",
                    "plan": [{"step": step.step, "status": step.status.name} for step in event.plan],
                })
            elif isinstance(event, ThreadTokenUsageUpdatedNotification):
                usage = event.token_usage.last
                self.usage.update(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens, total_tokens=usage.total_tokens)
                self.window = event.token_usage.model_context_window
                total = event.token_usage.total
                self.total = SessionTokenUsageRecord(
                    total.total_tokens, total.input_tokens, total.cached_input_tokens, None,
                    total.output_tokens, total.reasoning_output_tokens, 1, 0,
                )
            elif isinstance(event, TurnCompletedNotification):
                return await self.finish(event.turn)


@dataclass(frozen=True, slots=True)
class NativeKernel:
    """使用本机标准输入输出进程执行单轮，线程及回执跨进程保留。"""

    runtime: NativeRuntime
    history: ConversationHistoryPort
    elicitation: McpElicitationHandler | None = None
    review_request: ReviewIntent | None = None
    features: FeatureSettings = FeatureSettings()
    agents: AgentSettings = AgentSettings()
    sessions: NativeSessions | None = None
    tool_execution: ToolExecutionAdapter | None = None
    effect_journal: EffectJournalFactory | None = None

    @property
    def review(self) -> bool:
        """审查轮次仅使用内核的只读审查入口。"""
        return self.review_request is not None

    async def run(
        self, execution: TurnExecution, preferences: Payload, session: McpSessionPort | None,
        tools: list[Payload], options: typing.Mapping[str, ThawedJsonValue],
        factory: OutputSessionFactory | None,
    ) -> RunResult:
        """沿用当前轮次的输出、转录和取消生命周期。"""
        prepared = prepare_stream_turn(execution, options, session_factory=factory)
        ctx, output = execution.context, prepared.output_session
        if ctx.transcript_factory is None:
            raise RuntimeError("缺少转录工厂")
        transcript = ctx.transcript_factory(ctx.transcript_path, session_id=ctx.sid, turn_id=ctx.turn_id)
        result = RunResult(status="interrupted")
        activity = TurnActivityProjector(output.context, output.activity)
        sink = NativeOutput(output, transcript, ResponseIdentity(ctx.turn_id, 1, 1, 1), {}, {}, activity, set())
        transcript.open()
        try:
            await output.open()
            await activity.request_model_wait("initial")
            await output.presentation.emit(build_run_started_view(
                metadata=dict(execution.metadata), message=execution.message, pref_config=preferences,
                workdir=ctx.cwd, permissions=ctx.permissions, turn_id=ctx.turn_id,
            ))
            record_turn_started(transcript, execution)
            sink.input_event = prepared.callbacks.input_event
            try:
                exported = {} if self.review else host_tools(tools)
                callbacks = HostCallbacks(ctx, exported, preferences, self.elicitation)
                sink.host = callbacks
                if exported:
                    if session is None or self.tool_execution is None or self.effect_journal is None:
                        raise RuntimeError("缺少本轮宿主工具执行端口")
                    callbacks.runner = ClientToolCallRunner(
                        session=session, presentation=output.presentation,
                        tools=host_catalog(tools, exported), pref_config=preferences,
                        tool_execution=self.tool_execution,
                        activity=activity, effect_journal=self.effect_journal(cid=ctx.cid, sid=ctx.sid),
                    )
                result = await self._execute(execution, callbacks, sink)
            except ImportError as exc:
                result = RunResult(status="failed", error=f"请安装匹配的本地执行 SDK (agent-runtime-sdk 0.1.0) · {exc}")
            except (OSError, sqlite3.Error, RuntimeError, ValueError) as exc:
                result = RunResult(status="failed", error=str(exc))
            if result.ok:
                if ctx.session_state is not None:
                    ctx.session_state.remember_assistant_reply(result.assistant_text)
                    if sink.total:
                        previous = self.history.load_context_usage(ctx.cid, ctx.sid)
                        ctx.session_state.record_context_usage(ContextUsageRecord(
                            ctx.cid, ctx.sid, ctx.turn_id, previous.event_seq + 1 if previous else 1,
                            1, sink.window, sink.usage.get("total_tokens"), sink.total, "provider",
                            ctx.model or "local", "local",
                        ))
                await output.presentation.emit(build_run_completed_view(result.usage))
            elif result.error:
                await output.presentation.emit(build_failure_view("turn.failed", result.error))
        except asyncio.CancelledError:
            if prepared.callbacks.interrupted:
                prepared.callbacks.interrupted()
            raise
        finally:
            try:
                settled = sink.submission_result or result
                record_turn_finished(transcript, status=settled.status, usage=settled.usage, error=settled.error)
                if prepared.callbacks.stream_end:
                    prepared.callbacks.stream_end("settled" if result.ok else "cancelled" if result.status == "interrupted" else "fatal")
                await activity.turn_terminal(normalize_turn_terminal_status(result.status))
            finally:
                transcript.close()
                await output.close(blink=result.status != "interrupted")
        return result

    async def _execute(
        self, execution: TurnExecution, host: HostCallbacks, sink: NativeOutput,
    ) -> RunResult:
        """仅在执行边界一致时复用连接，提交开始后禁止自动重试。"""
        from agent_runtime import AgentRuntimeError

        ctx = execution.context
        self.runtime.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        config = self.runtime.configure(
            ctx.cwd, host.preferences, None,
            features=FeatureSettings() if self.review else self.features, agents=self.agents,
        )
        extensions = self.runtime.extensions(ctx.cwd, include_mcp=not self.review)
        config = with_mcp_environment(config, extensions)
        params: Payload = {
            "cwd": ctx.cwd, "sandbox": ctx.permissions.sandbox_mode,
            "approvalPolicy": ctx.permissions.approval_policy,
            "approvalsReviewer": ctx.permissions.approvals_reviewer,
        }
        instructions = "\n".join(filter(None, (execution.system_message, *execution.additional_context)))
        if instructions:
            params["developerInstructions"] = instructions
        try:
            async with connect_thread(
                self.runtime, self.sessions, host, config, params, extensions, self.history, review=self.review,
            ) as connection:
                client, tid = connection.client, connection.tid
                if not tid:
                    raise RuntimeError("内核未确认线程")
                await verify_hooks(client, tid, extensions)
                try:
                    result = await self._submit(client, tid, execution, sink)
                except (AgentRuntimeError, OSError, TimeoutError) as exc:
                    if client.receipts.turn(tid, ctx.turn_id):
                        return RunResult(status="reconciliation_required", error=f"执行结果待对账，未自动重试 · {exc}")
                    raise
                menu = self.runtime.mcp_menu() if self.runtime.mcp_menu else None
                if menu is not None and "mcp_servers" in extensions:
                    await project_servers(client, tid, menu)
                connection.reusable = result.status == "completed"
                return result
        except (AgentRuntimeError, OSError, TimeoutError) as exc:
            return RunResult(status="failed", error=str(exc))

    async def _submit(
        self, client: AsyncAgentRuntimeClient, tid: str,
        execution: TurnExecution, sink: NativeOutput,
    ) -> RunResult:
        """在发送前原子占用幂等键，重复请求只读历史，不重放副作用。"""
        key = execution.context.turn_id
        ctx = execution.context
        state = ctx.session_state
        sink.source_thread = (tid, client)
        sink.submission_result = RunResult(status="reconciliation_required", error="内核执行结果待确认")
        if state is not None:
            state.observe_kernel_turn(ctx.cid, ctx.sid, key, terminal=False)
        try:
            if self.review_request is not None:
                submission = await client.review_once(tid, key, review_target(self.review_request))
            else:
                submission = await client.submit_once(
                    tid, key, turn_inputs(execution.message, execution.input_payload.get("attachments", ())),
                )
            if not submission.submitted or submission.turn_id is None:
                sink.submission_result = await sink.finish(await client.reconcile_turn(tid, key))
            else:
                sink.submission_result = await self._stream_turn(client, tid, submission.turn_id, execution, sink)
            return sink.submission_result
        finally:
            if state is not None and sink.submission_result is not None and sink.submission_result.status in {"completed", "failed", "interrupted"}:
                state.observe_kernel_turn(ctx.cid, ctx.sid, key, terminal=True)

    async def _stream_turn(
        self, client: AsyncAgentRuntimeClient, tid: str, turn_id: str,
        execution: TurnExecution, sink: NativeOutput,
    ) -> RunResult:
        """绑定活动轮次控制并在取消时核验内核结果。"""
        key = execution.context.turn_id
        from agent_runtime import AgentRuntimeError

        accepted: dict[str, bool | None] = {}

        async def steer(value: SteerTurnInput) -> bool | None:
            """只投递一次，无法确认时交给前端保留草稿。"""
            message_id = value.client_message_id
            if message_id in accepted:
                return accepted[message_id]
            accepted[message_id] = None
            try:
                items = turn_inputs(value.text, value.attachments)
            except ValueError:
                accepted[message_id] = False
                return False
            try:
                await client.turn_steer(tid, turn_id, items)
            except (AgentRuntimeError, OSError):
                return None
            accepted[message_id] = True
            payload: Payload = {"content": value.text, "client_message_id": message_id}
            if value.attachments:
                payload["attachments"] = [thaw_object(file, field_name="attachment") for file in value.attachments]
            sink.transcript.append("message.created", actor="user", payload=payload)
            if sink.input_event is not None:
                sink.input_event(TurnInputAcceptedEvent(
                    type="turn.input.accepted", turn_id=key, client_message_id=message_id,
                ))
            return True

        scope = (execution.context.cid, execution.context.sid, key)
        active = (tid, client)
        if sink.host is not None and not self.review:
            sink.host.active_turn = (tid, turn_id)
        if self.sessions is not None and not self.review:
            self.sessions.controls[scope] = steer
            self.sessions.active_threads[scope[1]] = active
        try:
            if sink.input_event is not None:
                sink.input_event(MarkerEvent(type="turn.started", cid=scope[0], sid=scope[1], turn_id=key))
            return await sink.stream(client, turn_id)
        except asyncio.CancelledError:
            if sink.host is not None:
                sink.host.active_turn = None
            with contextlib.suppress(AgentRuntimeError, OSError, TimeoutError):
                async with asyncio.timeout(3):
                    await client.turn_interrupt(tid, turn_id)
                    sink.submission_result = await sink.finish(await client.reconcile_turn(tid, key))
            raise
        finally:
            if sink.host is not None:
                sink.host.active_turn = None
            if self.sessions is not None and self.sessions.controls.get(scope) is steer:
                del self.sessions.controls[scope]
                if self.sessions.active_threads.get(scope[1]) is active:
                    del self.sessions.active_threads[scope[1]]
            client.unregister_turn_notifications(turn_id)


@dataclass(frozen=True, slots=True)
class NativeCompaction:
    """手动压缩当前工作区已绑定的本地线程。"""

    runtime: NativeRuntime
    cwd: str
    sessions: NativeSessions | None = None

    async def stream(self, *, cid: str, sid: str, pref_config: Payload) -> typing.AsyncIterator[CompactEvent]:
        """只压缩已绑定的线程，以本次新增的压缩记录确认终态。"""
        if not self.runtime.home.is_dir():
            yield CompactEvent("failed", error_type="empty_history")
            return
        binding = ThreadBinding(self.runtime.home, self.cwd, cid, sid)
        tid = binding.resolve()
        if not tid:
            yield CompactEvent("failed", error_type="empty_history")
            return
        from agent_runtime import (
            AgentRuntimeError,
            AsyncAgentRuntimeClient,
            ReceiptStore,
        )
        from agent_runtime.errors import JsonRpcError
        from agent_runtime.generated.v2_all import (
            ContextCompactionThreadItem,
            ThreadStatusChangedNotification,
        )

        if self.sessions is not None:
            await self.sessions.close_session(cid, sid)
        yield CompactEvent("started", cid=cid, sid=sid)
        attempted = False
        history = None
        try:
            with ReceiptStore(str(self.runtime.home / "receipts.sqlite3")) as store:
                config = self.runtime.configure(self.cwd, pref_config, store, operation="compact")
                extensions = self.runtime.extensions(self.cwd)
                async with AsyncAgentRuntimeClient(with_mcp_environment(config, extensions)) as client:
                    await client.initialize()
                    resumed = await client.thread_resume(tid, {
                        "sandbox": "read-only", "approvalPolicy": "never", "config": extensions,
                    })
                    await verify_hooks(client, tid, extensions)
                    known = {turn.id for turn in resumed.thread.turns}
                    attempted = True
                    try:
                        await client.thread_compact(tid)
                    except JsonRpcError:
                        attempted = False
                        raise
                    # SDK 将轮次事件隔离在专用队列，压缩接口只返回空回执。
                    active = False
                    async with asyncio.timeout(180):
                        while True:
                            event = (await client.next_notification()).payload
                            if not isinstance(event, ThreadStatusChangedNotification) or event.thread_id != tid:
                                continue
                            active = active or event.status.root.type == "active"
                            if active and event.status.root.type == "idle":
                                break
                    history = []
                    async with asyncio.timeout(10):
                        async for current in recent_turns(client, tid, limit=4, full=True):
                            if current.id in known:
                                break
                            history.append(current)
                            if any(isinstance(i.root, ContextCompactionThreadItem) for i in current.items):
                                break
        except (AgentRuntimeError, OSError, ValueError) as exc:
            if history is None:
                if attempted:
                    yield CompactEvent("unknown", cid=cid, sid=sid, message="压缩结果待确认")
                else:
                    yield CompactEvent("failed", cid=cid, sid=sid, message=str(exc))
                return

        for turn in history:
            item = next((i.root for i in turn.items if isinstance(i.root, ContextCompactionThreadItem)), None)
            if item is None:
                continue
            if turn.status.value == "inProgress":
                break
            yield CompactEvent(
                "completed" if turn.status.value == "completed" else "failed",
                cid=cid, sid=sid, turn_id=turn.id, item_id=item.id,
                latency_ms=_compaction_latency(item), message=turn.error.message if turn.error else "",
            )
            return
        yield CompactEvent("unknown", cid=cid, sid=sid, message="未找到压缩完成记录")


if __name__ == '__main__':
    pass
