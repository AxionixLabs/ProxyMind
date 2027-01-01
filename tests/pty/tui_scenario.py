# -*- coding: utf-8 -*-

"""驱动真实 TUI 子进程场景并输出统一的可核对事实。

这些场景共享同一 PTY 子进程协议、Controller 替身和 ScenarioFacts 生命周期；保持整体可以避免
父进程验收与子进程事实格式漂移。只有出现独立协议或资源 owner 时才按该职责拆分。
"""

import argparse
import asyncio
import contextlib
import json
import sys
import time
import typing
from dataclasses import (
    dataclass,
    field,
)
from pathlib import Path

from prompt_toolkit.application import Application

from agent.adapters.protocol.activity_events import TurnActivityProjector
from agent.application.approvals.coordinator import ApprovalCoordinator
from agent.application.views.builders.tools import (
    build_generic_tool_result_view,
    build_tool_start_view,
)
from agent.ports import (
    AssistantTextDelta,
    OutputSurfaceContext,
    ResponseIdentity,
)
from agent.ports.workspace import (
    FileSearchMatch,
    FileSearchQuery,
    FileSearchUpdate,
)
from agent.protocol.json_value import (
    ThawedJsonValue,
    freeze_json,
    thaw_object,
)
from frontends.interaction.contracts import PromptContext
from frontends.tui.adapters.application import TuiApplicationSink
from frontends.tui.adapters.input import create_tui_input
from frontends.tui.adapters.session import create_tui_output_session
from frontends.tui.adapters.terminal_context import in_terminal
from frontends.tui.contracts.menu import (
    MenuOption,
    MenuRequest,
)
from frontends.tui.contracts.text import FragmentBlock
from frontends.tui.core.interrupt import InterruptDisposition
from frontends.tui.core.queued import TuiSubmission
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.core.submission import TuiInterruptRequested
from frontends.tui.features.conversation import confirm_delete_session
from frontends.tui.features.model import next_model_reasoning_effort
from frontends.tui.features.transcript_export import _filename_prompt
from frontends.tui.session.turn import execute_tui_model_turn
from frontends.tui.session.turn_input import TuiTurnInputControl
from agent.application.config.skills import SkillSpec
from observability import reset_sinks
from protocol.schema.stream_events import (
    MarkerEvent,
    TurnCompletedEvent,
    TurnInputAcceptedEvent,
)
from agent.ports.conversation import ConfirmedTurn
from agent.protocol.commands import (
    SteerTurnInput,
    TurnCoordinates,
)


class _ScenarioFileSearch:
    """向真实补全菜单提供固定的异步文件候选。"""

    @contextlib.asynccontextmanager
    async def open(self, root: Path, publish: FileSearchUpdate) -> typing.AsyncIterator[FileSearchQuery]:
        """只响应当前工作区的文件补全场景。"""
        assert root == Path.cwd().resolve()

        async def query(text: str) -> None:
            """按场景给定的完整输入返回候选，忽略中间按键。"""
            await asyncio.sleep(0)
            matches = (FileSearchMatch("tests/pty/tui_scenario.py", is_directory=False),)
            publish(text, matches if text == "tui_scen" else ())

        yield query


class LocalTurn:
    """记录终端输入和取消，输入接收由场景独立驱动。"""

    def __init__(self):
        self.steer_requests = []
        self.interrupt_requests = []
        self.cancelled = asyncio.Event()
        self.terminal = None

    def cancel(self):
        self.interrupt_requests.append(_TURN_ID)
        self.cancelled.set()

    async def steer(self, cid, sid, turn_id, value: SteerTurnInput):
        assert (cid, sid, turn_id) == (_CID, _SID, _TURN_ID)
        self.steer_requests.append(value)
        return None

    async def reconcile_turn(self, coordinates: TurnCoordinates):
        return ConfirmedTurn(coordinates, self.terminal) if self.terminal else None

    async def fork_session(self, **kwargs):
        raise AssertionError("unexpected fork")


_CID = "cid-pty"
_SID = "sid-pty"
_TURN_ID = "turn-pty"


@dataclass(frozen=True, slots=True)
class SubmissionFact:
    """保存跨进程验收可核对的一次提交事实。"""

    value: str
    editable_text: str
    queue_only: bool
    shell_mode: bool
    client_message_id: str
    paste_values: tuple[str, ...]
    attachments: tuple[dict[str, ThawedJsonValue], ...]
    extras: dict[str, ThawedJsonValue]

    @classmethod
    def from_submission(
        cls,
        submission: TuiSubmission,
        *,
        queue_only: bool,
    ) -> "SubmissionFact":
        """从产品提交对象提取不含密钥的稳定字段。"""
        attachments = tuple(
            thaw_object(
                freeze_json(item, field_name="PTY submission attachment"),
                field_name="PTY submission attachment",
            )
            for item in submission.attachments
        )
        extras = thaw_object(
            freeze_json(submission.extras, field_name="PTY submission extras"),
            field_name="PTY submission extras",
        )
        return cls(
            value=submission.value,
            editable_text=submission.editable_text,
            queue_only=queue_only,
            shell_mode=submission.shell_mode,
            client_message_id=submission.client_message_id,
            paste_values=tuple(sorted(submission.paste_store.values())),
            attachments=attachments,
            extras=extras,
        )

    def to_json(self) -> dict[str, ThawedJsonValue]:
        """转换为可直接持久化的 JSON 对象。"""
        return {
            "value": self.value,
            "editable_text": self.editable_text,
            "queue_only": self.queue_only,
            "shell_mode": self.shell_mode,
            "client_message_id": self.client_message_id,
            "paste_values": list(self.paste_values),
            "attachments": list(self.attachments),
            "extras": dict(self.extras),
        }


class ScenarioFacts:
    """拥有单个真实 TUI 场景的脱敏事实文件。"""

    def __init__(self, path: Path, scenario: str) -> None:
        self.path = path
        self.scenario = scenario
        self.stage = "starting"
        self.submissions: list[SubmissionFact] = []
        self.details: dict[str, ThawedJsonValue] = {}

    def record_submission(
        self,
        submission: TuiSubmission,
        *,
        queue_only: bool,
    ) -> None:
        """按实际交付顺序记录提交。"""
        self.submissions.append(SubmissionFact.from_submission(
            submission,
            queue_only=queue_only,
        ))

    def set_detail(self, name: str, value: ThawedJsonValue) -> None:
        """记录单个具名业务或生命周期事实。"""
        self.details[name] = value

    def write(self) -> None:
        """原子替换当前场景事实，供父进程稳定轮询。"""
        payload: dict[str, ThawedJsonValue] = {
            "scenario": self.scenario,
            "stage": self.stage,
            "submissions": [item.to_json() for item in self.submissions],
            "details": dict(self.details),
        }
        temporary = self.path.with_name(f"{self.path.name}.tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        deadline = time.monotonic() + 1.0
        while True:
            try:
                temporary.replace(self.path)
                return None
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.005)


class _Attachments:
    """提供 Turn input control 所需的最小附件所有权边界。"""

    def __init__(self, items: tuple[dict[str, str], ...] = ()) -> None:
        self._items = list(items)

    def has_pending_attachments(self) -> bool:
        """返回是否仍有待绑定附件。"""
        return bool(self._items)

    def consume_pending_attachments(self) -> list[dict[str, str]]:
        """一次性交付全部待绑定附件。"""
        items = list(self._items)
        self._items.clear()
        return items

    def pending_attachments_snapshot(self) -> tuple[dict[str, str], ...]:
        """返回当前附件快照。"""
        return tuple(self._items)

    def replace_pending_attachments(
        self,
        items: typing.Iterable[dict[str, str]],
    ) -> None:
        """替换当前附件所有权。"""
        self._items = list(items)


class _TurnState:
    """提供 Turn input control 所需的扩展输入所有权边界。"""

    def __init__(self, extras: dict[str, str] | None = None) -> None:
        self._extras = dict(extras or {})

    def consume_pending_prompt_extras(self) -> dict[str, str]:
        """一次性交付全部扩展输入。"""
        extras = dict(self._extras)
        self._extras.clear()
        return extras

    def replace_pending_prompt_extras(self, extras: dict[str, str]) -> None:
        """替换当前扩展输入所有权。"""
        self._extras = dict(extras)


@dataclass(slots=True)
class _Controller:
    """组合测试场景中的附件端口。"""

    attach: _Attachments


@dataclass(slots=True)
class _ActionCounter:
    """保存真实按键场景中的具名动作次数。"""

    value: int = 0


@dataclass(slots=True)
class _ReasoningEffortState:
    """保存真实按键场景中的当前推理强度与切换记录。"""

    value: str = "medium"
    transitions: list[str] = field(default_factory=list)


async def _wait_until(
    predicate: typing.Callable[[], bool],
    description: str,
    *,
    timeout: float = 10.0,
) -> None:
    """在共享截止时间内等待稳定业务条件。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise TimeoutError(f"timed out waiting for {description}")
        await asyncio.sleep(0.01)


def _ready(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """同时发布可见就绪标记和跨进程事实。"""
    runtime.append_block(
        FragmentBlock((("", f"PTY TUI READY {facts.scenario}"),)),
        kind="notice",
    )
    facts.stage = "ready"
    facts.write()


def _active_turn(
    runtime: TuiRuntime,
    *,
    attachments: tuple[dict[str, str], ...] = (),
    extras: dict[str, str] | None = None,
    started: bool = True,
) -> tuple[TuiTurnInputControl, LocalTurn]:
    """创建使用真实输入控制器和本地取消入口的活动 Turn。"""
    server = LocalTurn()
    control = TuiTurnInputControl(
        _Controller(_Attachments(attachments)),
        runtime,
        _TurnState(extras),
        cid=_CID,
        sid=_SID,
        turn_id=_TURN_ID,
        protocol_client=server,
    )
    control.bind_local_execution(server.cancel)
    if started:
        control.handle_event(MarkerEvent(
            type="turn.started",
            turn_id=_TURN_ID,
        ))
    return control, server


def _complete_turn(
    control: TuiTurnInputControl,
    server: LocalTurn,
    *,
    status: str = "completed",
) -> None:
    """把测试 Turn 推进到权威终态。"""
    completed_status = "interrupted" if status == "interrupted" else "completed"
    server.terminal = completed_status
    control.bind_local_execution(None)
    control.handle_event(TurnCompletedEvent(
        type="turn.completed",
        turn_id=_TURN_ID,
        event_seq=2,
        status=completed_status,
        last_event_seq=2,
        completed_at=1.0,
    ))


async def _close_turn(
    runtime: TuiRuntime,
    control: TuiTurnInputControl,
) -> None:
    """解除活动输入绑定并关闭 Turn control。"""
    runtime.bind_interrupt_handler(None)
    runtime.bind_turn_input_handler(None)
    runtime.bind_queued_restore_handler(None)
    await control.close()
    runtime.set_execution_active(False)


async def _run_idle(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """读取一次空闲提交并保存产品生成的结构化载荷。"""
    _ready(runtime, facts)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    if facts.scenario == "completion_tab":
        await _wait_until(
            lambda: runtime.screen.input.buffer.text == "/fork",
            "slash completion application",
        )
        facts.stage = "completion_applied"
        facts.write()
    elif facts.scenario == "completion_skill":
        await _wait_until(
            lambda: runtime.screen.input.buffer.text == "$browser ",
            "skill completion application",
        )
        facts.stage = "completion_applied"
        facts.write()
    elif facts.scenario == "completion_file":
        await _wait_until(
            lambda: runtime.screen.input.buffer.text == (
                f"{Path('tests/pty/tui_scenario.py')} "
            ),
            "file completion application",
        )
        facts.stage = "completion_applied"
        facts.write()
    await reader
    submission = runtime.consume_submission_payload()
    if submission is None:
        raise RuntimeError("idle TUI submission payload is missing")
    facts.record_submission(submission, queue_only=False)


async def _run_editor_keys(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证真实终端中的 Emacs 风格单词编辑和 kill-buffer 链。"""
    _ready(runtime, facts)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "one two three",
        "editor input",
    )
    facts.stage = "editor_input"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.cursor_position == 8,
        "word-left movement",
    )
    facts.stage = "word_left"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.cursor_position == 13,
        "word-right movement",
    )
    facts.stage = "word_right"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.cursor_position == 8,
        "word-left return movement",
    )
    facts.stage = "word_delete_ready"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "one two ",
        "forward word deletion",
    )
    facts.stage = "word_deleted"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "one two three",
        "kill-buffer yank",
    )
    facts.stage = "word_yanked"
    facts.write()
    facts.set_detail(
        "editor_cursor",
        runtime.screen.input.buffer.cursor_position,
    )
    facts.stage = "editor_complete"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(
        acknowledgment.exists,
        "editor key assertion acknowledgment",
    )
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)


async def _run_ctrl_z(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证 Ctrl+Z 不进入编辑器且恢复后草稿继续可编辑。"""
    _ready(runtime, facts)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "draft",
        "Ctrl+Z draft",
    )
    facts.stage = "ctrl_z_ready"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "draftx",
        "Ctrl+Z resume input",
    )
    facts.set_detail(
        "ctrl_z_text",
        runtime.screen.input.buffer.text,
    )
    facts.set_detail(
        "ctrl_z_cursor",
        runtime.screen.input.buffer.cursor_position,
    )
    facts.stage = "ctrl_z_resumed"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(
        acknowledgment.exists,
        "Ctrl+Z assertion acknowledgment",
    )
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)


async def _run_history_search_keys(
    runtime: TuiRuntime,
    facts: ScenarioFacts,
) -> None:
    """验证 Ctrl-R/S 搜索在真实终端中前后移动并恢复草稿。"""
    _ready(runtime, facts)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "draft",
        "history-search draft",
    )
    facts.stage = "history_input"
    facts.write()
    await _wait_until(
        lambda: runtime.input_model.history_search_active,
        "history-search activation",
    )
    facts.stage = "history_open"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "alpha new",
        "newest history match",
    )
    facts.stage = "history_newest"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "alpha old",
        "older history match",
    )
    facts.stage = "history_older"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "alpha new",
        "newer history match",
    )
    facts.stage = "history_newer"
    facts.write()
    await _wait_until(
        lambda: (
            runtime.screen.input.buffer.text == "draft"
            and not runtime.input_model.history_search_active
        ),
        "history-search cancellation",
    )
    facts.set_detail(
        "history_restored_cursor",
        runtime.screen.input.buffer.cursor_position,
    )
    facts.stage = "history_restored"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(
        acknowledgment.exists,
        "history-search assertion acknowledgment",
    )
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)


async def _run_reasoning_effort_keys(
    runtime: TuiRuntime,
    facts: ScenarioFacts,
) -> None:
    """验证真实终端中的四个推理强度快捷键及草稿所有权。"""
    effort = _ReasoningEffortState()

    def step(direction: typing.Literal["lower", "raise"]) -> None:
        """记录由真实输入分派触发的一次相邻档位切换。"""
        next_effort = next_model_reasoning_effort(effort.value, direction)
        if next_effort is not None:
            effort.value = next_effort
            effort.transitions.append(next_effort)

    def decrease() -> None:
        """应用一次降低动作并维护当前测试档位。"""
        step("lower")

    def increase() -> None:
        """应用一次提高动作并维护当前测试档位。"""
        step("raise")

    runtime.bind_reasoning_effort_shortcuts(
        decrease=decrease,
        increase=increase,
    )
    _ready(runtime, facts)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model medium"))
    )
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "effort draft",
        "reasoning effort draft",
    )
    facts.stage = "effort_input"
    facts.write()

    for expected, stage in (
        ("high", "alt_raise"),
        ("xhigh", "shift_raise"),
        ("high", "shift_lower"),
        ("medium", "alt_lower"),
    ):
        await _wait_until(
            lambda expected=expected: bool(
                effort.transitions and effort.transitions[-1] == expected
            ),
            f"reasoning effort {stage}",
        )
        facts.stage = stage
        facts.write()

    facts.set_detail("effort_sequence", list(effort.transitions))
    facts.set_detail("effort_draft", runtime.screen.input.buffer.text)
    facts.stage = "effort_complete"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(
        acknowledgment.exists,
        "reasoning effort assertion acknowledgment",
    )
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)


async def _run_active_inputs(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证活动 Turn 的 Enter steer、Tab queue 和 Shell queue。"""
    control, server = _active_turn(
        runtime,
        attachments=({"kind": "image", "name": "screen.png"},),
        extras={"source": "selection"},
    )
    delivered = asyncio.Event()

    def submit(submission: TuiSubmission, queue_only: bool) -> bool:
        """记录真实按键意图并交给产品 Turn control。"""
        facts.record_submission(submission, queue_only=queue_only)
        handled = control.submit(submission, queue_only)
        if len(facts.submissions) == 3:
            delivered.set()
        return handled

    runtime.bind_turn_input_handler(submit)
    runtime.bind_queued_restore_handler(control.restore_draft)
    _ready(runtime, facts)
    runtime.set_execution_active(True)
    facts.stage = "accepting"
    facts.write()
    await asyncio.wait_for(delivered.wait(), timeout=10.0)
    await _wait_until(
        lambda: len(server.steer_requests) == 1,
        "single steer request",
    )
    first = facts.submissions[0]
    control.handle_event(TurnInputAcceptedEvent(
        type="turn.input.accepted",
        turn_id=_TURN_ID,
        client_message_id=first.client_message_id,
    ))
    facts.set_detail("steer_request_count", len(server.steer_requests))
    facts.set_detail("interrupt_request_count", len(server.interrupt_requests))
    facts.set_detail("queued_active", runtime.submissions.queued_messages.active)
    facts.set_detail("pending_active", runtime.submissions.pending_steers.active)
    _complete_turn(control, server)
    await _close_turn(runtime, control)


async def _run_stream_input_latency(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """使用真实 TUI 持续投递正文，同时让父进程验证输入上屏。"""
    context = OutputSurfaceContext(
        surface_id="surface-stream-input", cid=_CID, sid=_SID,
        turn_id=_TURN_ID, agent_id="root",
    )
    session = create_tui_output_session("", context=context, runtime=runtime, animate=True)
    activity = TurnActivityProjector(context, session.activity)
    identity = ResponseIdentity(_TURN_ID, 1, 1, 1)
    release = facts.path.with_suffix(".release")
    runtime.set_execution_active(True)
    _ready(runtime, facts)
    await session.open()
    try:
        await activity.request_model_wait("initial")
        await asyncio.sleep(0.15)
        metrics, composition = runtime.activity.frame_metrics()
        if metrics is not None:
            facts.set_detail("activity_ticks", metrics.ticks)
            facts.set_detail("activity_skipped", metrics.skipped)
            facts.set_detail("activity_max_lateness_ms", metrics.max_lateness_seconds * 1000)
            facts.set_detail("activity_max_composition_ms", composition * 1000)
        await activity.assistant_buffered(identity, "item-stream-input")
        first_revision = runtime.screen.application.render_counter
        started = time.perf_counter()
        count = 0
        facts.stage = "streaming"
        facts.write()
        while count < 30 or not release.exists():
            if time.perf_counter() - started > 10.0:
                raise TimeoutError("stream input observation was not released")
            await session.content.emit(AssistantTextDelta(
                f"stream chunk {count:04d} **value**\n",
                identity, item_id="item-stream-input",
            ))
            count += 1
            await asyncio.sleep(0.02)
        facts.set_detail("stream_chunks", count)
        facts.set_detail("render_revisions", runtime.screen.application.render_counter - first_revision)
        facts.set_detail("draft", runtime.screen.input.buffer.text)
        requests, unchanged = runtime.screen.activity_frame_counts()
        facts.set_detail("activity_frame_requests", requests)
        facts.set_detail("activity_frames_unchanged", unchanged)
    finally:
        await session.close()
        runtime.set_execution_active(False)


async def _run_non_steer_enter(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证中断阶段 Enter 转为下一轮队列。"""
    control, server = _active_turn(
        runtime,
        attachments=({"kind": "image", "name": "queued.png"},),
        extras={"source": "selection"},
    )
    delivered = asyncio.Event()

    def submit(submission: TuiSubmission, queue_only: bool) -> bool:
        """记录不可 steer 阶段的真实 Enter 意图。"""
        handled = control.submit(submission, queue_only)
        captured = runtime.submissions.queued_messages.pop_last()
        if captured is None:
            raise RuntimeError("non-steer submission was not queued")
        facts.record_submission(captured, queue_only=queue_only)
        runtime.submissions.queued_messages.append(captured)
        delivered.set()
        return handled

    runtime.bind_turn_input_handler(submit)
    runtime.bind_queued_restore_handler(control.restore_draft)
    control.request_interrupt()
    await _wait_until(
        lambda: len(server.interrupt_requests) == 1,
        "interrupt request before non-steer input",
    )
    _ready(runtime, facts)
    runtime.set_execution_active(True)
    facts.stage = "accepting"
    facts.write()
    await asyncio.wait_for(delivered.wait(), timeout=10.0)
    facts.set_detail("steer_request_count", len(server.steer_requests))
    facts.set_detail("interrupt_request_count", len(server.interrupt_requests))
    facts.set_detail("queued_active", runtime.submissions.queued_messages.active)
    facts.stage = "queued"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(
        acknowledgment.exists,
        "parent screen assertion acknowledgment",
    )
    _complete_turn(control, server, status="interrupted")
    await _close_turn(runtime, control)


async def _run_ctrl_c_draft(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证活动 Turn 的首次 Ctrl-C 仅清除已有草稿。"""
    counter = _ActionCounter()
    saw_draft = False

    def interrupt() -> InterruptDisposition:
        """记录是否错误触发了 Turn 中断。"""
        counter.value += 1
        return InterruptDisposition.CONSUMED

    runtime.bind_interrupt_handler(interrupt)
    _ready(runtime, facts)
    runtime.set_execution_active(True)
    facts.stage = "accepting"
    facts.write()
    while True:
        text = runtime.screen.input.buffer.text
        if text:
            saw_draft = True
        if saw_draft and not text:
            break
        await asyncio.sleep(0.01)
    facts.set_detail("draft_cleared", True)
    facts.set_detail("interrupt_invocations", counter.value)
    runtime.bind_interrupt_handler(None)
    runtime.set_execution_active(False)


async def _run_interrupt_feedback(
    runtime: TuiRuntime,
    facts: ScenarioFacts,
    *,
    phase: str,
) -> None:
    """经产品轮次执行器验收按键反馈，远端回执和终态由父进程放行。"""
    control, server = _active_turn(runtime, started=phase != "early")
    context = OutputSurfaceContext(
        surface_id="surface-interrupt-feedback", cid=_CID, sid=_SID,
        turn_id=_TURN_ID, agent_id="root",
    )
    session = create_tui_output_session("", context=context, animate=True, runtime=runtime)
    activity = TurnActivityProjector(context, session.activity)
    request_started = server.cancelled
    release_terminal = facts.path.with_suffix(".terminal")
    suppressed_frames = _ActionCounter()
    stale_frames: list[str] = []

    def capture_interrupted_frame(application: Application[None]) -> None:
        """检查完整产品渲染帧，避免只抽样时遗漏旧动画短暂复现。"""
        screen = application.renderer.last_rendered_screen
        if not runtime.turn_output_suppressed or screen is None:
            return
        suppressed_frames.value += 1
        for cells in screen.data_buffer.values():
            line = "".join(cells[column].char for column in sorted(cells))
            if any(label in line for label in (
                "Thinking", "Calling", "Inspecting window · Running", "Reconnecting", "Retrying", "Waiting",
                "LATE OUTPUT MUST STAY HIDDEN", "long-running command",
            )):
                stale_frames.append(line)

    runtime.screen.application.after_render += capture_interrupted_frame

    async def turn() -> None:
        """在中断前后持续投递旧轮事件，检查重试和迟到输出不会复活动画。"""
        await session.open()
        await activity.request_model_wait("initial")
        identity = ResponseIdentity(_TURN_ID, 1, 1, 1)
        if phase == "streaming":
            await activity.assistant_buffered(identity, "item-feedback")
            await session.content.emit(AssistantTextDelta(
                "partial response\n", identity, item_id="item-feedback",
            ))
        elif phase in {"tool", "sky"}:
            name = "cua_repl_js" if phase == "sky" else "remote_tool"
            await activity.tool_started("call-feedback", "builtin" if phase == "sky" else "client", name=name)
            await session.presentation.emit(build_tool_start_view(
                name, {"title": "Inspecting window", "code": "await target.observe()"} if phase == "sky" else {},
                call_id="call-feedback",
            ))
        elif phase == "provider_retry":
            await activity.provider_retry_started(presentation_epoch=1, round_no=1, attempt=2)
        elif phase == "terminal_wait":
            await activity.terminal_wait_started(
                "call-feedback", "process-feedback", command="long-running command",
            )
        _ready(runtime, facts)
        facts.stage = "feedback_ready"
        facts.write()
        if phase == "scrollback":
            await _wait_until(facts.path.with_suffix(".handoff").exists, "output handoff start")
            async with in_terminal(preserve_input_mode=True):
                facts.stage = "feedback_handoff"
                facts.write()
                await _wait_until(facts.path.with_suffix(".resume").exists, "output handoff release")
        await request_started.wait()
        if phase == "early":
            control.handle_event(MarkerEvent(type="turn.started", turn_id=_TURN_ID))
        await session.content.emit(AssistantTextDelta(
            "LATE OUTPUT MUST STAY HIDDEN\n", identity, item_id="item-feedback",
        ))
        await activity.tool_started("late-tool", "client", name="remote_tool")
        await session.presentation.emit(build_tool_start_view(
            "remote_tool", {"query": "late"}, call_id="late-tool",
        ))
        await session.presentation.emit(build_generic_tool_result_view(
            "remote_tool", "LATE OUTPUT MUST STAY HIDDEN", ok=True, call_id="late-tool",
        ))
        facts.stage = "feedback_pending"
        facts.write()
        while not release_terminal.exists():
            await activity.provider_retry_started(presentation_epoch=1, round_no=1, attempt=3)
            await activity.provider_retry_completed()
            await activity.request_model_wait("server_thinking")
            if runtime.document.active_block is not None or runtime.screen.activity_block is not None:
                raise AssertionError("interrupted Turn presentation became visible again")
            await asyncio.sleep(0.02)
        facts.set_detail("pending_before_terminal", runtime.execution_active)
        facts.set_detail("queued_before_terminal", runtime.submissions.queued_messages.active)
        facts.set_detail("steer_requests", len(server.steer_requests))
        facts.set_detail("suppressed_frames", suppressed_frames.value)
        facts.set_detail("stale_frames", stale_frames)
        if phase == "slow_ack":
            await _wait_until(lambda: bool(server.interrupt_requests), "delayed receipt delivery")
        _complete_turn(control, server, status="interrupted")
        await activity.turn_terminal("interrupted")

    try:
        await execute_tui_model_turn(
            TuiApplicationSink(runtime), runtime, turn(), turn_input_control=control,
        )
        if phase == "exit_pending":
            if server.terminal is not None:
                raise AssertionError("local exit unexpectedly waited for completion")
            return
        facts.set_detail("interrupt_requests", len(server.interrupt_requests))
        facts.set_detail("accepted_interrupts", len(server.interrupt_requests))
        facts.set_detail("restored_draft", runtime.screen.input.buffer.text)
        await session.close()
        facts.stage = "feedback_restored"
        facts.write()
        try:
            follow_up = await runtime.read_message(PromptContext(model="test-model"))
        except TuiInterruptRequested:
            if phase != "exit_settled":
                raise
            return
        facts.set_detail("follow_up", follow_up)
        next_context = OutputSurfaceContext(
            surface_id="surface-follow-up", cid=_CID, sid=_SID,
            turn_id="next-turn", agent_id="root",
        )
        following = create_tui_output_session("", context=next_context, runtime=runtime)
        next_activity = TurnActivityProjector(next_context, following.activity)

        async def next_turn() -> None:
            """以真实下一轮生命周期验证恢复后提交及正文去重。"""
            await following.open()
            try:
                await next_activity.request_model_wait("initial")
                facts.stage = "feedback_settled"
                facts.write()
                await _wait_until(facts.path.with_suffix(".ack").exists, "settled screen assertion")
                identity = ResponseIdentity("next-turn", 1, 1, 1)
                await next_activity.assistant_buffered(identity, "next-answer")
                await following.content.emit(AssistantTextDelta(
                    "FOLLOW-UP RESPONSE\n", identity, item_id="next-answer",
                ))
                await next_activity.turn_terminal("completed")
            finally:
                await following.close()

        await execute_tui_model_turn(TuiApplicationSink(runtime), runtime, next_turn())
    finally:
        runtime.screen.application.after_render -= capture_interrupted_frame
        await session.close()


async def _run_ctrl_c_exit(
    runtime: TuiRuntime,
    facts: ScenarioFacts,
    *,
    phase: str,
) -> None:
    """验证活动 Turn 重复中断保持会话，Ctrl-D 结束本地观察。"""
    control, server = _active_turn(runtime, started=phase != "early")
    output_session = None
    activity = None
    if phase in {"thinking", "streaming", "tool", "retry", "terminal_wait"}:
        context = OutputSurfaceContext(
            surface_id=f"surface-pty-{phase}",
            cid=_CID,
            sid=_SID,
            turn_id=_TURN_ID,
            agent_id="root",
        )
        output_session = create_tui_output_session(
            "",
            context=context,
            animate=False,
            runtime=runtime,
        )
        await output_session.open()
        activity = TurnActivityProjector(context, output_session.activity)
        if phase == "thinking":
            await activity.request_model_wait("initial")
        elif phase == "streaming":
            identity = ResponseIdentity(_TURN_ID, 1, 1, 1)
            await activity.request_model_wait("initial")
            await activity.assistant_buffered(identity, "item-pty-stream")
            await output_session.content.emit(AssistantTextDelta(
                "partial response\n",
                identity,
                item_id="item-pty-stream",
            ))
        elif phase == "tool":
            await activity.tool_started(
                "call-pty-tool",
                "client",
                name="shell_command",
            )
        elif phase == "retry":
            await activity.provider_retry_started(presentation_epoch=1, round_no=1, attempt=2)
        elif phase == "terminal_wait":
            await activity.terminal_wait_started(
                "call-pty-wait",
                "process-pty",
                command="long-running command",
            )
        facts.set_detail("surface_phase", phase)
        surface_block = (
            runtime.document.active_block
            if phase == "streaming"
            else runtime.screen.activity_block
        )
        if surface_block is None:
            raise RuntimeError(f"{phase} did not produce a visible Turn surface")
        facts.set_detail(
            "surface_text",
            "".join(text for _style, text in surface_block.fragments),
        )
    if phase == "late":
        _complete_turn(control, server)
    elif phase == "stream_closed":
        control.handle_stream_end("fatal")
    counter = _ActionCounter()

    def interrupt() -> InterruptDisposition:
        """调用产品幂等中断控制并保留 TUI 消费语义。"""
        counter.value += 1
        control.request_interrupt()
        return InterruptDisposition.CONSUMED

    runtime.bind_interrupt_handler(interrupt)
    _ready(runtime, facts)
    runtime.set_execution_active(True)
    facts.stage = "accepting"
    facts.write()
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    await _wait_until(
        lambda: counter.value == 1,
        "first Ctrl-C interrupt",
    )
    if phase == "early":
        await _wait_until(
            lambda: len(server.interrupt_requests) == 1,
            "pre-start interrupt request",
        )
        facts.set_detail(
            "request_attempts_before_turn_started",
            len(server.interrupt_requests),
        )
        control.handle_event(MarkerEvent(
            type="turn.started",
            turn_id=_TURN_ID,
        ))
    if phase != "late":
        await _wait_until(
            lambda: len(server.interrupt_requests) == 1,
            "single local cancellation",
        )
    facts.stage = "interrupted_once"
    facts.write()
    await _wait_until(lambda: counter.value == 2, "repeated Ctrl-C interrupt")
    if reader.done() or runtime.submissions.interrupt_state.exit_requested:
        raise RuntimeError("repeated Ctrl-C exited an active Turn")
    facts.stage = "interrupted_twice"
    facts.write()
    try:
        await asyncio.wait_for(reader, timeout=10.0)
        raise RuntimeError("Ctrl-D did not exit TUI input")
    except EOFError:
        facts.set_detail("exit_kind", "eof")
    facts.set_detail("interrupt_invocations", counter.value)
    facts.set_detail("interrupt_request_count", len(server.interrupt_requests))
    if activity is not None:
        await activity.turn_terminal("interrupted")
    if output_session is not None:
        await output_session.close(blink=False)
    if phase != "late":
        _complete_turn(control, server, status="interrupted")
    await _close_turn(runtime, control)


async def _run_ctrl_c_idle(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证空闲主输入区单次 Ctrl-C 直接退出。"""
    _ready(runtime, facts)
    facts.stage = "accepting"
    facts.write()
    try:
        await runtime.read_message(PromptContext(model="test-model"))
        raise RuntimeError("idle Ctrl-C did not exit TUI input")
    except TuiInterruptRequested:
        facts.set_detail("exit_kind", "interrupt")


async def _run_ctrl_d_active(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证活动 Turn 的空草稿 Ctrl-D 请求中断并退出本地观察。"""
    control, server = _active_turn(runtime)
    counter = _ActionCounter()

    def interrupt() -> InterruptDisposition:
        """记录后续 Ctrl-C 的产品中断调用。"""
        counter.value += 1
        control.request_interrupt()
        return InterruptDisposition.CONSUMED

    runtime.bind_interrupt_handler(interrupt)
    _ready(runtime, facts)
    runtime.set_execution_active(True)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    facts.stage = "accepting"
    facts.write()
    try:
        await asyncio.wait_for(reader, timeout=10.0)
        raise RuntimeError("Ctrl-D did not exit an active Turn")
    except EOFError:
        facts.set_detail("exit_kind", "eof")
    await _wait_until(lambda: len(server.interrupt_requests) == 1, "interrupt before exit")
    facts.set_detail("interrupt_invocations", counter.value)
    facts.set_detail("interrupt_request_count", len(server.interrupt_requests))
    _complete_turn(control, server, status="interrupted")
    await _close_turn(runtime, control)


async def _run_queue_edit(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证最近一条 Tab 队列消息只恢复和重交付一次。"""
    control, server = _active_turn(runtime)
    delivered = asyncio.Event()

    def submit(submission: TuiSubmission, queue_only: bool) -> bool:
        """记录排队和编辑后重交付的两次输入。"""
        facts.record_submission(submission, queue_only=queue_only)
        handled = control.submit(submission, queue_only)
        if len(facts.submissions) == 2:
            delivered.set()
        return handled

    runtime.bind_turn_input_handler(submit)
    runtime.bind_queued_restore_handler(control.restore_draft)
    _ready(runtime, facts)
    runtime.set_execution_active(True)
    facts.stage = "accepting"
    facts.write()
    await _wait_until(
        lambda: len(facts.submissions) == 1,
        "queued input",
    )
    facts.stage = "queued"
    facts.write()
    await _wait_until(
        lambda: (
            runtime.screen.input.buffer.text == "edit once"
            and not runtime.submissions.queued_messages.active
        ),
        "queued input restoration",
    )
    facts.stage = "restored"
    facts.write()
    await asyncio.wait_for(delivered.wait(), timeout=10.0)
    await _wait_until(
        lambda: len(server.steer_requests) == 1,
        "edited steer request",
    )
    control.handle_event(TurnInputAcceptedEvent(
        type="turn.input.accepted",
        turn_id=_TURN_ID,
        client_message_id=facts.submissions[-1].client_message_id,
    ))
    facts.set_detail("queued_active", runtime.submissions.queued_messages.active)
    facts.set_detail("steer_request_count", len(server.steer_requests))
    _complete_turn(control, server)
    await _close_turn(runtime, control)


def _submission(value: str) -> TuiSubmission:
    """创建带稳定身份的恢复顺序测试提交。"""
    return TuiSubmission(
        value=value,
        editable_text=value,
        paste_store={},
        client_message_id=f"message-{value.replace(' ', '-')}",
    )


async def _run_interrupt_restore_order(
    runtime: TuiRuntime,
    facts: ScenarioFacts,
) -> None:
    """验证真实中断后的四层输入按稳定优先级恢复。"""
    control, server = _active_turn(runtime)

    def interrupt() -> InterruptDisposition:
        """把真实 Ctrl-C 交给活动 Turn 的中断控制器。"""
        control.request_interrupt()
        return InterruptDisposition.CONSUMED

    runtime.track_pending_steer(_submission("pending steer"))
    runtime.defer_rejected_steer(_submission("rejected steer"))
    runtime.defer_submission(_submission("tab follow up"))
    runtime.bind_interrupt_handler(interrupt)
    _ready(runtime, facts)
    runtime.set_execution_active(True)
    facts.stage = "accepting"
    facts.write()
    await _wait_until(
        lambda: len(server.interrupt_requests) == 1,
        "restore-order interrupt",
    )
    facts.stage = "interrupted"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "current draft",
        "draft typed during interruption",
    )
    runtime.begin_interrupt_settlement()
    runtime.finish_interrupted_presentation()
    if not runtime.restore_interrupted_submissions():
        raise RuntimeError("interrupted submissions were not restored")
    restored = runtime.screen.input.buffer.text
    facts.set_detail("restored_text", restored)
    facts.set_detail("pending_active", runtime.submissions.pending_steers.active)
    facts.set_detail("rejected_active", runtime.submissions.rejected_steers.active)
    facts.set_detail("queued_active", runtime.submissions.queued_messages.active)
    facts.stage = "restored"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(acknowledgment.exists, "restored screen acknowledgment")
    _complete_turn(control, server, status="interrupted")
    await _close_turn(runtime, control)


async def _run_nested_surfaces(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证补全与记录页依次拥有其活动按键。"""
    runtime.append_block(
        FragmentBlock((("", "needle in committed transcript"),)),
        kind="assistant",
    )
    _ready(runtime, facts)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    await _wait_until(
        lambda: (
            runtime.screen.input.buffer.text == "/f"
            and runtime.screen.input.buffer.complete_state is not None
        ),
        "slash completion surface",
    )
    facts.stage = "completion_open"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.input.buffer.complete_state is None,
        "slash completion close",
    )
    facts.set_detail("draft_after_completion", runtime.screen.input.buffer.text)
    facts.stage = "completion_closed"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.transcript_overlay.active,
        "transcript overlay",
    )
    facts.stage = "transcript_open"
    facts.write()
    facts.set_detail("draft_during_transcript", runtime.screen.input.buffer.text)
    await _wait_until(
        lambda: not runtime.screen.transcript_overlay.active,
        "transcript overlay close",
    )
    facts.set_detail("draft_after_transcript", runtime.screen.input.buffer.text)
    facts.stage = "surfaces_consumed"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(
        acknowledgment.exists,
        "nested surfaces assertion acknowledgment",
    )
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)


async def _run_approval_surface(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证各类审批表面消费按键且不改写主输入草稿。"""
    _ready(runtime, facts)
    composer_submission_count = _ActionCounter()

    def submit(submission: TuiSubmission, queue_only: bool) -> bool:
        """记录本应被审批表面拦截的主输入提交。"""
        _ = submission, queue_only
        composer_submission_count.value += 1
        return True

    runtime.bind_turn_input_handler(submit)
    runtime.set_execution_active(True)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "draft remains",
        "approval background draft",
    )
    render_counter = runtime.screen.application.render_counter
    approval = asyncio.create_task(
        ApprovalCoordinator(runtime).request(_approval_request(facts.scenario))
    )
    await _wait_until(
        lambda: (
            runtime.screen.approval.state is not None
            and runtime.screen.application.layout.current_control
            is runtime.screen.approval_control
            and runtime.screen.application.render_counter > render_counter
        ),
        "rendered approval focus",
    )
    facts.stage = "approval_open"
    facts.write()
    if facts.scenario == "approval_details":
        await _wait_until(
            lambda: runtime.screen.static_pager.active,
            "approval details pager",
        )
        facts.stage = "approval_pager_open"
        facts.write()
        await _wait_until(
            lambda: not runtime.screen.static_pager.active,
            "approval details pager close",
        )
        facts.stage = "approval_pager_closed"
        facts.write()
    decision = await approval
    facts.set_detail("approval_decision", decision)
    facts.set_detail("draft_after_approval", runtime.screen.input.buffer.text)
    facts.set_detail("composer_submission_count", composer_submission_count.value)
    facts.stage = "approval_consumed"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(
        acknowledgment.exists,
        "approval assertion acknowledgment",
    )
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)
    runtime.bind_turn_input_handler(None)
    runtime.set_execution_active(False)


def _approval_request(scenario: str) -> dict[str, ThawedJsonValue]:
    """返回真实 PTY 审批矩阵中指定类别的正式请求载荷。"""
    if scenario in {"approval_surface", "approval_command", "approval_details"}:
        return {
            "id": "approval-command-pty",
            "kind": "command",
            "tool": "shell_command",
            "command": "echo approval-surface",
            "available_decisions": [
                "accept",
                "acceptForSession",
                "decline",
                "cancel",
            ],
            "show_timer": False,
        }
    if scenario == "approval_amendment":
        return {
            "id": "approval-amendment-pty",
            "kind": "command",
            "tool": "shell_command",
            "command": "git clone https://example.test/repo.git",
            "proposed_execpolicy_amendment": {
                "id": "amendment-pty",
                "command_prefix": ["git", "clone"],
                "display": "git clone",
            },
            "available_decisions": [
                "accept",
                "acceptWithExecpolicyAmendment",
                "decline",
                "cancel",
            ],
            "show_timer": False,
        }
    if scenario == "approval_patch":
        return {
            "id": "approval-patch-pty",
            "tool": "apply_patch",
            "patch": "*** Begin Patch\n+approval surface",
            "show_timer": False,
        }
    if scenario == "approval_permissions":
        return {
            "kind": "request_permissions",
            "approval_id": "approval-permissions-pty",
            "call_id": "call-permissions-pty",
            "permissions": {"network": {"enabled": True}},
            "available_decisions": [
                "grantForTurn",
                "grantForTurnWithStrictAutoReview",
                "grantForSession",
                "decline",
                "cancel",
            ],
            "show_timer": False,
        }
    if scenario == "approval_network":
        return {
            "kind": "network_access",
            "approval_id": "approval-network-pty",
            "call_id": "call-network-pty",
            "host": "api.example.com",
            "protocol": "https",
            "port": 443,
            "command": ["xh", "HEAD", "https://api.example.com"],
            "available_decisions": [
                "accept",
                "acceptForSession",
                "applyNetworkPolicyAmendment",
                "decline",
                "cancel",
            ],
            "proposed_network_policy_amendment": {
                "host": "api.example.com",
                "protocol": "https",
                "port": 443,
                "action": "allow",
            },
            "show_timer": False,
        }
    if scenario == "approval_mcp":
        return {
            "kind": "mcp_tool_call",
            "approval_id": "approval-mcp-pty",
            "call_id": "call-mcp-pty",
            "server": "docs",
            "tool_name": "publish",
            "available_decisions": ["accept", "decline", "cancel"],
            "show_timer": False,
        }
    raise ValueError(f"unsupported approval PTY scenario: {scenario}")


async def _run_menu_surface(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证搜索与非搜索菜单拥有导航键且不会改写主输入。"""
    searchable = facts.scenario == "searchable_menu_surface"
    _ready(runtime, facts)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "draft remains",
        "menu background draft",
    )
    options = (
        MenuOption("first", "jk alpha" if searchable else "First"),
        MenuOption("second", "jk beta" if searchable else "Second"),
        MenuOption("third", "other" if searchable else "Third"),
    )
    menu = asyncio.create_task(runtime.select_menu(MenuRequest(
        title="Search menu" if searchable else "Menu surface",
        options=options,
        searchable=searchable,
    )))
    await _wait_until(
        lambda: (
            runtime.screen.menu.state is not None
            and runtime.screen.application.layout.current_control
            is runtime.screen.menu_control
        ),
        "focused menu surface",
    )
    facts.stage = "menu_open"
    facts.write()
    if searchable:
        await _wait_until(
            lambda: (
                runtime.screen.menu.state is not None
                and runtime.screen.menu.state.query == "jk"
            ),
            "search menu query",
        )
        facts.set_detail("menu_query", "jk")
        facts.stage = "menu_query"
        facts.write()
    await _wait_until(
        lambda: runtime.screen.menu.selected_index() == 1,
        "second menu selection",
    )
    facts.stage = "menu_moved"
    facts.write()
    result = await menu
    facts.set_detail("menu_result", str(result or ""))
    facts.set_detail("draft_after_menu", runtime.screen.input.buffer.text)
    facts.stage = "menu_consumed"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(acknowledgment.exists, "menu assertion acknowledgment")
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)


async def _run_delete_confirmation(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """在真实 TTY 中展示删除确认菜单并记录最终选择。"""
    _ready(runtime, facts)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    menu = asyncio.create_task(confirm_delete_session(
        runtime,
        cid="cid-delete-pty",
        sid="sid-delete-pty",
    ))
    await _wait_until(
        lambda: (
            runtime.screen.menu.state is not None
            and runtime.screen.application.layout.current_control
            is runtime.screen.menu_control
        ),
        "delete confirmation menu",
    )
    facts.stage = "delete_menu_open"
    facts.write()
    if facts.scenario == "delete_confirmation":
        await _wait_until(
            lambda: runtime.screen.menu.selected_index() == 1,
            "delete confirmation selection",
        )
        facts.stage = "delete_menu_moved"
        facts.write()
    result = await menu
    facts.set_detail("delete_confirmed", bool(result))
    facts.stage = "delete_menu_consumed"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(
        acknowledgment.exists,
        "delete confirmation assertion acknowledgment",
    )
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)


async def _run_export_filename(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证生产导出文件名表面的真实编辑和光标生命周期。"""
    _ready(runtime, facts)
    selection = asyncio.create_task(
        runtime.select_menu(_filename_prompt("sid-pty-export"))
    )
    await _wait_until(
        lambda: (
            runtime.screen.menu.state is not None
            and runtime.screen.menu.state.request.view_id
            == "conversation:export-filename"
        ),
        "export filename menu",
    )
    content = runtime.screen.menu_control.create_content(100, None)
    cursor = content.cursor_position
    facts.set_detail(
        "menu_control_focused",
        runtime.screen.application.layout.current_control
        is runtime.screen.menu_control,
    )
    facts.set_detail(
        "menu_window_focused",
        runtime.screen.application.layout.current_window
        is runtime.screen.menu_window,
    )
    facts.set_detail(
        "menu_content_cursor",
        [cursor.x, cursor.y] if cursor is not None else [],
    )
    facts.stage = "export_filename_open"
    facts.write()

    result = await selection
    facts.set_detail("export_filename_result", str(result or ""))
    facts.set_detail("draft_after_export", runtime.screen.input.buffer.text)
    facts.stage = "export_filename_consumed"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(
        acknowledgment.exists,
        "export filename assertion acknowledgment",
    )


async def _run_transcript_pager(runtime: TuiRuntime, facts: ScenarioFacts) -> None:
    """验证记录页导航键只改变记录视口并保留主输入草稿。"""
    for index in range(80):
        runtime.append_block(
            FragmentBlock((("", f"transcript line {index:02d}"),)),
            kind="assistant",
        )
    _ready(runtime, facts)
    reader = asyncio.create_task(
        runtime.read_message(PromptContext(model="test-model"))
    )
    await _wait_until(
        lambda: runtime.screen.input.buffer.text == "draft remains",
        "transcript background draft",
    )
    facts.stage = "transcript_input_ready"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.transcript_overlay.active,
        "transcript pager open",
    )
    initial_offset = runtime.screen.transcript_overlay.scroll_offset
    if initial_offset <= 0:
        raise RuntimeError("transcript pager did not open at the bottom")
    facts.set_detail("transcript_initial_offset", initial_offset)
    facts.stage = "transcript_scroll_open"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.transcript_overlay.scroll_offset == 0,
        "transcript jump to top",
    )
    facts.stage = "transcript_at_top"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.transcript_overlay.scroll_offset > 0,
        "transcript page down",
    )
    paged_offset = runtime.screen.transcript_overlay.scroll_offset
    facts.set_detail("transcript_paged_offset", paged_offset)
    facts.stage = "transcript_paged_down"
    facts.write()
    await _wait_until(
        lambda: runtime.screen.transcript_overlay.scroll_offset < paged_offset,
        "transcript enhanced page up",
    )
    facts.set_detail(
        "transcript_page_up_offset",
        runtime.screen.transcript_overlay.scroll_offset,
    )
    facts.stage = "transcript_paged_up"
    facts.write()
    await _wait_until(
        lambda: not runtime.screen.transcript_overlay.active,
        "transcript pager close",
    )
    facts.set_detail("draft_after_transcript", runtime.screen.input.buffer.text)
    facts.stage = "transcript_pager_consumed"
    facts.write()
    acknowledgment = facts.path.with_suffix(".ack")
    await _wait_until(
        acknowledgment.exists,
        "transcript pager assertion acknowledgment",
    )
    reader.cancel()
    await asyncio.gather(reader, return_exceptions=True)


async def _run(scenario: str, facts_path: Path) -> None:
    """在当前原生终端中运行指定产品 TUI 场景。"""
    reset_sinks()
    facts = ScenarioFacts(facts_path, scenario)
    runtime = TuiRuntime(input_obj=create_tui_input(sys.stdin))
    if scenario == "completion_skill":
        runtime.input_model.set_skills((SkillSpec(
            name="browser",
            description="Inspect a browser session",
            source="test",
            root=Path.cwd(),
            entry=Path.cwd() / "SKILL.md",
        ),))
    elif scenario == "completion_file":
        runtime.input_model.set_workspace_root(Path.cwd())
        runtime.input_model.file_search.bind(_ScenarioFileSearch())
    elif scenario == "history_search_keys":
        runtime.input_model.history.append_submission(
            "alpha old",
            {},
            shell_mode=False,
        )
        runtime.input_model.history.append_submission(
            "beta",
            {},
            shell_mode=False,
        )
        runtime.input_model.history.append_submission(
            "alpha new",
            {},
            shell_mode=False,
        )
    await runtime.open()
    try:
        if scenario in {
            "idle_enter",
            "idle_tab",
            "completion_tab",
            "completion_skill",
            "completion_file",
            "bracketed_paste",
            "focus_adjacent",
        }:
            await _run_idle(runtime, facts)
        elif scenario == "editor_keys":
            await _run_editor_keys(runtime, facts)
        elif scenario == "ctrl_z":
            await _run_ctrl_z(runtime, facts)
        elif scenario == "history_search_keys":
            await _run_history_search_keys(runtime, facts)
        elif scenario == "reasoning_effort_keys":
            await _run_reasoning_effort_keys(runtime, facts)
        elif scenario == "active_inputs":
            await _run_active_inputs(runtime, facts)
        elif scenario == "stream_input_latency":
            await _run_stream_input_latency(runtime, facts)
        elif scenario == "non_steer_enter":
            await _run_non_steer_enter(runtime, facts)
        elif scenario == "ctrl_c_draft":
            await _run_ctrl_c_draft(runtime, facts)
        elif scenario.startswith("interrupt_feedback_"):
            await _run_interrupt_feedback(
                runtime, facts, phase=scenario.removeprefix("interrupt_feedback_"),
            )
        elif scenario in {
            "ctrl_c_early",
            "ctrl_c_thinking",
            "ctrl_c_streaming",
            "ctrl_c_tool",
            "ctrl_c_retry",
            "ctrl_c_terminal_wait",
            "ctrl_c_late",
            "ctrl_c_stream_closed",
        }:
            await _run_ctrl_c_exit(
                runtime,
                facts,
                phase=scenario.removeprefix("ctrl_c_"),
            )
        elif scenario == "ctrl_c_idle":
            await _run_ctrl_c_idle(runtime, facts)
        elif scenario == "ctrl_d_active":
            await _run_ctrl_d_active(runtime, facts)
        elif scenario == "queue_edit":
            await _run_queue_edit(runtime, facts)
        elif scenario == "interrupt_restore_order":
            await _run_interrupt_restore_order(runtime, facts)
        elif scenario == "nested_surfaces":
            await _run_nested_surfaces(runtime, facts)
        elif scenario in {
            "approval_surface",
            "approval_command",
            "approval_details",
            "approval_amendment",
            "approval_patch",
            "approval_permissions",
            "approval_network",
            "approval_mcp",
        }:
            await _run_approval_surface(runtime, facts)
        elif scenario in {"menu_surface", "searchable_menu_surface"}:
            await _run_menu_surface(runtime, facts)
        elif scenario in {
            "delete_confirmation",
            "delete_confirmation_escape",
            "delete_confirmation_ctrl_c",
        }:
            await _run_delete_confirmation(runtime, facts)
        elif scenario == "export_filename":
            await _run_export_filename(runtime, facts)
        elif scenario == "transcript_pager":
            await _run_transcript_pager(runtime, facts)
        else:
            raise ValueError(f"unsupported PTY TUI scenario: {scenario}")
        facts.stage = "complete"
    finally:
        await runtime.close()
        facts.write()


def main() -> int:
    """解析测试入口参数并运行真实 TUI 场景。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("scenario")
    parser.add_argument("facts", type=Path)
    arguments = parser.parse_args()
    asyncio.run(_run(arguments.scenario, arguments.facts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
