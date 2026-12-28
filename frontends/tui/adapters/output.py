# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import json
import time
import typing
from functools import partial

from agent.ports import (
    ApprovalPresentationChanged,
    AssistantVisible,
    OutputActivityPort,
    OutputControlPort,
    OutputSurfaceContext,
)
from agent.ports.presentation import StyledBlock
from frontends.output.recording import StreamRecordWriter
from frontends.output.sanitize import sanitize_value
from frontends.terminal.text import (
    TerminalTextFilter,
    sanitize_terminal_line,
    sanitize_styled_block,
    sanitize_terminal_text,
)
from .markdown import (
    TuiMarkdownStreamRenderer,
    render_tui_assistant_markdown,
)
from .computer import ComputerPresentation
from .tool_calls import ToolCallPresentation
from ..core.assistant import TuiAssistantStream
from ..core.document import (
    TranscriptCellSource,
    TuiBlockKind,
    WidthBlockRenderer,
)
from ..core.models import (
    FormattedText,
    FragmentBlock,
)
from ..core.runtime import TuiRuntime
from ..core.stream_chunking import (
    StreamChunkingPolicy,
    StreamQueueSnapshot,
)
from ..core.styles import (
    assistant_block,
    assistant_continuation_block,
    styled_block_fragments,
    styled_fragment_block,
)
from ..rendering.fragments import (
    join_formatted_lines,
    wrap_formatted_lines,
)
from ..rendering.separators import final_message_separator

STREAM_RENDER_REGULAR_SEC = 1 / 20
STREAM_RENDER_SLOW_SEC = 1 / 12
STREAM_RENDER_VERY_SLOW_SEC = 1 / 8
STREAM_RENDER_COST_LIMIT_SEC = STREAM_RENDER_REGULAR_SEC / 4
STREAM_RENDER_LONG_TEXT_SIZE = 2000
STREAM_RENDER_HUGE_TEXT_SIZE = 50_000
STREAM_RESIZE_DEBOUNCE_SEC = 0.08
FINAL_RENDER_ASYNC_MIN_SIZE = 8_000

AssistantVisibleSink = typing.Callable[[AssistantVisible], None]


class TuiOutputControl(OutputControlPort):
    """把单轮流式内容写入持久 TUI。"""

    def __init__(
        self,
        log_file: str,
        *,
        runtime: TuiRuntime,
        activity: OutputActivityPort | None = None,
        surface_context: OutputSurfaceContext | None = None,
        assistant_visible: AssistantVisibleSink | None = None,
        animate: bool = True,
    ) -> None:
        """绑定持久 TUI 运行时与单轮输出记录。"""
        self.log_file = log_file
        self.runtime = runtime
        if (activity is None) != (surface_context is None):
            raise ValueError("terminal activity requires output surface context")
        self.activity = activity
        self.surface_context = surface_context
        self.animate = bool(animate)
        # 展示适配器读取已绑定的运行时及冻结能力，不依赖半初始化对象。
        self.computer = ComputerPresentation(self)
        self.tool_calls = ToolCallPresentation(self)
        self._assistant_visible_sink = assistant_visible
        self._assistant_visible_event: AssistantVisible | None = None
        self.assistant = TuiAssistantStream()
        self.record_writer = StreamRecordWriter(log_file)
        self._assistant_filter = TerminalTextFilter()
        self._markdown_stream = TuiMarkdownStreamRenderer(
            terminal_capabilities=runtime.terminal_capabilities,
        )
        self._stream_render_handle: asyncio.TimerHandle | None = None
        self._stream_resize_handle: asyncio.TimerHandle | None = None
        self._stream_resize_width: int | None = None
        self._stream_rendered_at: float = 0.0
        self._stream_render_cost_sec: float = 0.0
        self._stream_source_end: int = 0
        self._stream_committed_source_end: int = 0
        self._stream_stable_source_len: int = 0
        self._stream_stable_row_count: int = 0
        self._stream_width: int = 0
        self._stream_block = FragmentBlock(())
        self._stream_rows: list[FormattedText] = []
        self._stream_visible_rows: int = 0
        self._stream_oldest_pending_at: float | None = None
        self._stream_chunking = StreamChunkingPolicy()
        self._before_render_registered: bool = True
        self._final_render_active: bool = False
        self._had_work_activity: bool = False
        self._needs_final_message_separator: bool = False
        self.runtime.screen.application.before_render += (
            self._sync_stream_width
        )

    @property
    def terminal_width(self) -> int:
        """返回当前 TUI 宽度。"""
        return self.runtime.terminal_width

    @property
    def terminal_height(self) -> int:
        """返回当前 TUI 高度。"""
        return self.runtime.terminal_height

    @staticmethod
    def _audit_payload(arguments: dict[str, typing.Any]) -> str:
        """生成工具参数审计 JSON。"""
        try:
            value = sanitize_value(arguments, max_depth=6, max_items=50)
            return json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
        except Exception as exc:
            return json.dumps(
                {"error": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False,
                separators=(",", ":"),
            )

    def _render_markdown_block(
        self,
        text: str,
        *,
        continuation: bool = False
    ) -> FragmentBlock:
        """把一段稳定 Markdown 正文渲染为助手展示块。"""
        return render_tui_assistant_markdown(
            text,
            self.terminal_width,
            hyperlinks=self.runtime.hyperlinks_enabled,
            continuation=continuation,
            terminal_capabilities=self.runtime.terminal_capabilities,
        )

    def _source_renderer(
        self,
        *,
        continuation: bool
    ) -> typing.Callable[[str, int], FragmentBlock]:
        """返回与助手正文块类型一致的源码重排函数。"""
        return partial(
            render_tui_assistant_markdown,
            hyperlinks=self.runtime.hyperlinks_enabled,
            continuation=continuation,
            terminal_capabilities=self.runtime.terminal_capabilities,
        )

    def _finish_assistant_filter(self, *, render: bool) -> None:
        """收束流式控制序列，并按需刷新新增的换行。"""
        tail = self._assistant_filter.finish()
        if not tail:
            return None

        self.record_writer.write(tail)
        self.assistant.append(tail)

        if render:
            self._update_stream_display(tail)

    def _update_stream_display(self, delta: str) -> None:
        """首帧即时展示，后续完整源码行统一交给已有帧预算解析。"""
        if self.animate:
            if "\n" in delta:
                if self._stream_oldest_pending_at is None:
                    self._stream_oldest_pending_at = time.monotonic()
                self._schedule_stream_render()
        elif self._collect_complete_source_lines():
            self._reveal_all_stream_rows()

    def _schedule_stream_render(self) -> None:
        """立即展示首帧，并把后续增量合并到自适应帧预算。"""
        loop = asyncio.get_running_loop()
        now = loop.time()
        elapsed = now - self._stream_rendered_at
        interval = self._stream_render_interval()

        if (
            self._stream_render_handle is None
            and (
            self._stream_rendered_at <= 0.0
            or elapsed >= interval
        )
        ):
            self._stream_rendered_at = now
            self._render_stream_frame()
            self._schedule_pending_stream_frame(loop)
            return None

        if self._stream_render_handle is None:
            self._stream_render_handle = loop.call_later(
                max(0.0, interval - elapsed),
                self._flush_stream_render,
                loop,
            )

    def _flush_stream_render(self, loop: asyncio.AbstractEventLoop) -> None:
        """展示帧预算内合并的最新流式正文。"""
        self._stream_render_handle = None

        if self.runtime.turn_output_suppressed:
            self._discard_visible_output_state()
            return None

        if not self.assistant.active:
            self._stream_rendered_at = 0.0
            return None

        self._stream_rendered_at = loop.time()
        self._render_stream_frame()
        self._schedule_pending_stream_frame(loop)

    def _render_stream_frame(self) -> None:
        """在一次视觉事务内解析完整源码、揭示显示行并记录总成本。"""
        started_at = time.perf_counter()

        with self.runtime.screen.visual_update():
            source_changed = self._collect_complete_source_lines()
            pending = len(self._stream_rows) - self._stream_visible_rows
            if pending <= 0 and not source_changed:
                return None

            if pending > 0:
                now = time.monotonic()
                oldest_age_sec = (
                    None
                    if self._stream_oldest_pending_at is None
                    else max(0.0, now - self._stream_oldest_pending_at)
                )
                decision = self._stream_chunking.decide(
                    StreamQueueSnapshot(
                        pending_rows=pending,
                        oldest_age_sec=oldest_age_sec,
                    ),
                    now=now,
                )
                self._stream_visible_rows = min(
                    len(self._stream_rows),
                    self._stream_visible_rows + decision.row_count,
                )
                self._render_visible_stream_rows()

            if self._stream_visible_rows >= len(self._stream_rows):
                self._stream_oldest_pending_at = None
                # 队列真正清空时通知策略，避免小增量继承追赶模式。
                self._stream_chunking.decide(
                    StreamQueueSnapshot(pending_rows=0, oldest_age_sec=None),
                    now=time.monotonic(),
                )

        self._stream_render_cost_sec = max(
            0.0,
            time.perf_counter() - started_at,
        )

    def _stream_render_interval(self) -> float:
        """按正文规模和上一帧成本返回流式刷新间隔。"""
        if (
            len(self.assistant.text) >= STREAM_RENDER_HUGE_TEXT_SIZE
            or self._stream_render_cost_sec >= STREAM_RENDER_REGULAR_SEC
        ):
            return STREAM_RENDER_VERY_SLOW_SEC

        if (
            len(self.assistant.text) >= STREAM_RENDER_LONG_TEXT_SIZE
            or self._stream_render_cost_sec >= STREAM_RENDER_COST_LIMIT_SEC
        ):
            return STREAM_RENDER_SLOW_SEC

        return STREAM_RENDER_REGULAR_SEC

    def _schedule_pending_stream_frame(
        self,
        loop: asyncio.AbstractEventLoop
    ) -> None:
        """在仍有待揭示显示行时安排下一帧。"""
        if (
            self._stream_visible_rows >= len(self._stream_rows)
            or self._stream_render_handle is not None
        ):
            return None

        # 间隔以帧开始时间为基准，已发生的渲染耗时不重复等待。
        # 即使已超预算，也通过事件循环调度而非同步补播。
        delay = max(
            0.0,
            self._stream_render_interval() - (loop.time() - self._stream_rendered_at),
        )
        self._stream_render_handle = loop.call_later(
            delay,
            self._flush_stream_render,
            loop,
        )

    def _cancel_stream_render(self) -> None:
        """取消待展示帧并重置流式刷新时钟。"""
        handle = self._stream_render_handle

        self._stream_render_handle = None
        self._stream_rendered_at = 0.0
        self._stream_render_cost_sec = 0.0
        self._stream_chunking.reset()

        if handle is not None:
            handle.cancel()

    def _collect_complete_source_lines(self) -> bool:
        """把新收到的完整源码行送入增量 Markdown 渲染器。"""
        newline = self.assistant.text.rfind("\n", self._stream_source_end)
        if newline < self._stream_source_end:
            return False
        return self._refresh_stream_rows(newline + 1)

    def _refresh_stream_rows(self, source_end: int) -> bool:
        """按最新完整源码前缀生成可排队的终端显示行。"""
        end = max(
            self._stream_source_end,
            min(len(self.assistant.text), source_end),
        )
        width = max(1, int(self.terminal_width) - 2)
        if end == self._stream_source_end and width == self._stream_width:
            return False
        if end == self._stream_source_end:
            self._rewrap_stream_rows(width)
            return True

        source = self.assistant.text[
            self._stream_committed_source_end:end
        ]
        block = self._render_stream_block(source, width=width)

        self._stream_source_end = end
        self._stream_block = block

        self._capture_stable_stream_prefix(width)

        self._replace_stream_rows(
            wrap_formatted_lines(list(block.fragments), width=width),
            width=width,
        )

        if self._stream_visible_rows < len(self._stream_rows):
            if self._stream_oldest_pending_at is None:
                self._stream_oldest_pending_at = time.monotonic()
        else:
            self._stream_oldest_pending_at = None
        return True

    def _rewrap_stream_rows(self, width: int) -> None:
        """在终端宽度变化时从完整源码重建活动显示行。"""
        block = self._render_stream_block(
            self.assistant.text[
                self._stream_committed_source_end:self._stream_source_end
            ],
            width=max(1, int(width)),
        )
        self._stream_block = block

        self._capture_stable_stream_prefix(width)

        rows = wrap_formatted_lines(
            list(block.fragments),
            width=max(1, int(width)),
        )

        had_visible_rows = self._stream_visible_rows > 0

        self._replace_stream_rows(
            rows,
            width=max(1, int(width)),
            render_visible=False,
        )
        if had_visible_rows:
            self._stream_visible_rows = len(rows)
            self._stream_oldest_pending_at = None
            self._render_visible_stream_rows()

    def _render_stream_block(
        self,
        source: str,
        *,
        width: int,
    ) -> FragmentBlock:
        """按当前内容宽度渲染一份增量 Markdown 快照。"""
        try:
            return self._markdown_stream.render(
                source,
                hyperlinks=False,
                width=width,
            )
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            self._markdown_stream.reset()
            return FragmentBlock(styled_block_fragments(
                StyledBlock(plain_text=source),
            ))

    def _capture_stable_stream_prefix(self, width: int) -> None:
        """记录当前增量快照中可独立提交的稳定前缀。"""
        source_len, block = self._markdown_stream.stable_prefix()

        if not self.runtime.active or source_len <= 0:
            source_len = 0
            block = FragmentBlock(())

        self._stream_stable_source_len = source_len

        self._stream_stable_row_count = len(wrap_formatted_lines(
            list(block.fragments),
            width=max(1, int(width)),
        )) if block.fragments else 0

    def _replace_stream_rows(
        self,
        rows: list[FormattedText],
        *,
        width: int,
        render_visible: bool = True,
    ) -> None:
        """替换显示行快照，并原子刷新已经可见的可变尾部。"""
        old_visible = self._stream_rows[:self._stream_visible_rows]

        self._stream_width = width
        self._stream_rows = rows
        self._stream_visible_rows = min(
            self._stream_visible_rows,
            len(rows),
        )

        visible_changed = bool(
            self._stream_visible_rows
            and old_visible != rows[:self._stream_visible_rows]
        )
        if visible_changed and render_visible:
            self._render_visible_stream_rows()

    def _sync_stream_width(self, _application: typing.Any) -> None:
        """在布局计算前记录稳定后的活动正文目标宽度。"""
        if self._final_render_active or self.runtime.turn_output_suppressed:
            self._cancel_stream_resize()
            return None

        width = max(1, int(self.terminal_width) - 2)
        if not self._stream_source_end or width == self._stream_width:
            self._cancel_stream_resize()
            return None

        # 动画等原因触发的同宽度重绘不得延后已安排的重排。
        if self._stream_resize_handle is not None and self._stream_resize_width == width:
            return None
        self._cancel_stream_resize()

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._flush_stream_resize(width)
            return None

        self._stream_resize_width = width
        self._stream_resize_handle = loop.call_later(
            STREAM_RESIZE_DEBOUNCE_SEC,
            self._flush_stream_resize,
            width,
        )

    def _flush_stream_resize(self, width: int) -> None:
        """在终端尺寸稳定后按最终宽度重排活动 Markdown。"""
        self._stream_resize_handle = None
        self._stream_resize_width = None
        if self._final_render_active or self.runtime.turn_output_suppressed:
            return None
        current_width = max(1, int(self.terminal_width) - 2)
        if current_width != width:
            # 目标已经变化，按最新尺寸重新防抖，不上屏过期布局。
            self._sync_stream_width(self.runtime.screen.application)
            return None
        if self._stream_source_end and width != self._stream_width:
            with self.runtime.screen.visual_update():
                self._rewrap_stream_rows(width)

    def _cancel_stream_resize(self) -> None:
        """取消等待中的活动 Markdown 尺寸重排。"""
        handle = self._stream_resize_handle
        self._stream_resize_handle = None
        self._stream_resize_width = None
        if handle is not None:
            handle.cancel()

    def _unregister_before_render(self) -> None:
        """移除当前单轮输出注册的布局回调。"""
        if not self._before_render_registered:
            return None
        self.runtime.screen.application.before_render -= self._sync_stream_width
        self._before_render_registered = False

    def _reveal_all_stream_rows(self) -> None:
        """一次揭示当前已经渲染完成的全部显示行。"""
        if not self._stream_rows:
            return None
        self._stream_visible_rows = len(self._stream_rows)
        self._stream_oldest_pending_at = None
        self._render_visible_stream_rows()

    def _render_visible_stream_rows(self) -> bool:
        """把变化后的完整显示行作为一个动态正文快照上屏。"""
        changed = self._set_visible_stream_block()
        stabilized = self._commit_visible_stream_prefix()

        return changed or stabilized

    def _set_visible_stream_block(self) -> bool:
        """把当前可见行设置为活动助手正文。"""
        visible = join_formatted_lines(
            self._stream_rows[:self._stream_visible_rows]
        )
        continuation = self._stream_committed_source_end > 0

        renderer = (
            assistant_continuation_block
            if continuation
            else assistant_block
        )

        block = renderer(FragmentBlock(tuple(visible)))

        raw_text = self._pending_stream_text(
            end=self._stream_source_end,
        )

        if (
            self.runtime.document.active_kind == "assistant"
            and self.runtime.document.active_block == block
            and self.runtime.document.active_raw_text == raw_text
            and self.runtime.document.active_stream_continuation
            == continuation
        ):
            return False

        with self.runtime.screen.visual_update():
            self._notify_assistant_visible()
            return self.runtime.set_active_renderable(
                block,
                kind="assistant",
                raw_text=raw_text,
                stream_continuation=continuation,
                gap_before=1 if continuation else None,
            )

    def bind_assistant_visibility(self, event: AssistantVisible) -> None:
        """绑定下一次真实正文上屏必须提交的 Item 可见性事实。"""
        if not isinstance(event, AssistantVisible):
            raise TypeError("assistant visible event is required")
        self._assistant_visible_event = event

    def _notify_assistant_visible(self) -> None:
        """在当前 visual transaction 内提交已绑定的可见性事实。"""
        event = self._assistant_visible_event
        sink = self._assistant_visible_sink
        if event is not None and sink is not None:
            sink(event)

    def _commit_visible_stream_prefix(self) -> bool:
        """提交已经完整显示且不再变化的 Markdown 前缀。"""
        source_len = self._stream_stable_source_len
        row_count = self._stream_stable_row_count

        if (
            source_len <= 0
            or self._stream_visible_rows < row_count
        ):
            return False

        start = self._stream_committed_source_end
        end = min(self._stream_source_end, start + source_len)

        if end <= start:
            return False

        continuation = start > 0

        raw_text = self.assistant.text[start:end]

        block = self._render_markdown_block(
            raw_text,
            continuation=continuation,
        )

        remaining_visible_rows = max(
            0,
            self._stream_visible_rows - row_count,
        )

        with self.runtime.screen.visual_update():
            self.runtime.commit_active_stream_prefix(
                block,
                raw_text=raw_text,
                source_renderer=self._source_renderer(
                    continuation=continuation,
                ),
                source_render_width=self.terminal_width,
            )
            self._stream_committed_source_end = end
            self._rebuild_stream_tail(
                visible_rows=remaining_visible_rows,
            )
            self._set_visible_stream_block()

        return True

    def _rebuild_stream_tail(self, *, visible_rows: int) -> None:
        """在稳定前缀提交后从剩余源码重建活动尾部。"""
        width = max(1, int(self._stream_width))
        source = self._pending_stream_text(end=self._stream_source_end)

        self._markdown_stream.reset()
        block = self._render_stream_block(source, width=width)
        rows = wrap_formatted_lines(
            list(block.fragments),
            width=width,
        )

        self._stream_block = block
        self._capture_stable_stream_prefix(width)
        self._replace_stream_rows(
            rows,
            width=width,
            render_visible=False,
        )
        self._stream_visible_rows = min(
            max(0, int(visible_rows)),
            len(rows),
        )
        # 稳定前缀提交不会让仍待展示的旧行重新变成新到达内容。
        if self._stream_visible_rows < len(rows):
            if self._stream_oldest_pending_at is None:
                self._stream_oldest_pending_at = time.monotonic()
        else:
            self._stream_oldest_pending_at = None

    def _reset_stream_state(self) -> None:
        """清空当前增量渲染和显示行队列。"""
        self._cancel_stream_resize()
        self._markdown_stream.reset()

        self._stream_source_end = 0
        self._stream_committed_source_end = 0
        self._stream_stable_source_len = 0
        self._stream_stable_row_count = 0
        self._stream_width = 0
        self._stream_block = FragmentBlock(())
        self._stream_rows = []
        self._stream_visible_rows = 0
        self._stream_oldest_pending_at = None

    def _active_stream_text(self) -> str:
        """返回当前完整流式正文。"""
        return self.assistant.text

    def _pending_stream_text(self, *, end: int | None = None) -> str:
        """返回尚未提交为稳定块的流式源码。"""
        source_end = len(self.assistant.text) if end is None else int(end)
        return self.assistant.text[
            self._stream_committed_source_end:source_end
        ]

    def note_work_activity(self) -> None:
        self._had_work_activity = True
        self._needs_final_message_separator = True

    def complete_work_segment(self) -> None:
        """以已经提交的稳定记录结束工作段，不再为该段补画分隔线。"""
        self._needs_final_message_separator = False

    def mark_stream_boundary(self) -> None:
        """标记下一段流式内容边界。"""
        self._finish_assistant_filter(render=True)
        self.assistant.mark_boundary()

    def record_tool_arguments(
        self,
        name: str,
        arguments: dict[str, typing.Any],
        *,
        call_id: typing.Optional[str] = None
    ) -> None:
        """记录工具调用参数审计信息。"""
        tool_name = sanitize_terminal_line(name) or "tool"
        safe_call_id = sanitize_terminal_line(call_id)
        call_part = f" call_id={safe_call_id}" if safe_call_id else ""

        self.record_writer.write_audit(
            f"# tool_args tool={tool_name}{call_part} arguments={self._audit_payload(arguments)}"
        )

    def record_presentation_block(self, text: str) -> None:
        """把原位完成的展示正文写入当前输出记录。"""
        value = sanitize_terminal_text(text)
        if value:
            self.record_writer.write(value, block=True)

    def flush(self) -> None:
        """刷新当前输出记录。"""
        self.record_writer.flush()

    async def open(self) -> None:
        """打开当前输出记录。"""
        self._had_work_activity = False
        self._needs_final_message_separator = False
        await self.record_writer.open()
        if self.activity is not None:
            try:
                await self.runtime.bind_approval_activity(
                    self._approval_presentation_changed,
                )
            except BaseException:
                await self.record_writer.close()
                raise
        self.runtime.activity.bind_tool_renderer(self.tool_calls)
        self.runtime.activity.bind_tool_renderer(self.computer)

    async def _approval_presentation_changed(self, active: bool) -> None:
        """把真实人工审批批次的占用交给当前会话的唯一活动所有者。"""
        activity = self.activity
        context = self.surface_context
        if activity is None or context is None:
            raise RuntimeError("approval presentation requires an output surface")
        await activity.emit(ApprovalPresentationChanged(
            surface_id=context.surface_id,
            turn_id=context.turn_id,
            active=active,
        ))

    async def complete_turn(self, *, duration_ms: int | None = None) -> None:
        """固定已完成的正文，再按权威或本地耗时提交完成分隔线。"""
        if self.runtime.turn_output_suppressed:
            self._discard_visible_output_state()
            return None
        if duration_ms is not None:
            elapsed_sec = max(0, duration_ms) / 1000
        else:
            elapsed_sec = self.runtime.activity.wait_elapsed_seconds()
        await self._commit_current()
        await self._append_pending_separator(elapsed_sec=elapsed_sec)

    async def stop(self, *, blink: bool = True) -> None:
        """提交当前内容并关闭记录。"""
        _ = blink
        try:
            self.computer.finish()
            self.tool_calls.finish()
            await self._commit_current()
            await self.record_writer.close()
        finally:
            self.runtime.unbind_approval_activity(
                self._approval_presentation_changed,
            )
            self._cancel_stream_resize()
            self._unregister_before_render()

    async def append_assistant_delta(
        self,
        chunk: typing.Optional[str],
        *,
        visible: AssistantVisible | None = None,
    ) -> None:
        """向当前 TUI assistant 正文追加一段原始增量。"""
        if not chunk:
            return None

        if self.runtime.turn_output_suppressed:
            self._discard_visible_output_state()
            self.record_writer.write(sanitize_terminal_text(str(chunk)))
            return None

        await self.prepare_assistant_output()
        if visible is not None:
            self.bind_assistant_visibility(visible)
        raw_text = self.assistant.prepare_delta(str(chunk))

        text = self._assistant_filter.feed(raw_text)
        if not text:
            return None

        self.record_writer.write(text)

        self.assistant.append(text)
        self._update_stream_display(text)

    async def prepare_assistant_output(self) -> None:
        """先提交前段正文和工作分隔线，避免清除下一 Item 的可见性绑定。"""
        if self.runtime.turn_output_suppressed:
            return None
        self.computer.suspend()
        self.tool_calls.suspend()
        await self._append_pending_separator(elapsed_sec=None)

    async def prepare_external_output(self) -> None:
        """在外部展示前提交当前流式内容。"""
        self.assistant.discard_boundary()
        await self._commit_current()

    async def supersede_assistant_presentation(self) -> None:
        """原子提交旧正文、追加审计提示并为新 Attempt 开启独立助手块。"""
        if self.runtime.turn_output_suppressed:
            self._discard_visible_output_state()
            return None
        notice = FragmentBlock((
            ("class:notice", "↻ Previous attempt interrupted; retrying"),
        ))

        self.assistant.discard_boundary()
        await self._commit_current()

        with self.runtime.screen.visual_update():
            self.runtime.append_block(
                notice,
                kind="notice",
            )

    async def settle_stream(self) -> None:
        """渲染当前未换行尾部并立即揭示全部完整显示行。"""
        if self.runtime.turn_output_suppressed:
            self._discard_visible_output_state()
            return None
        self._cancel_stream_render()
        self._finish_assistant_filter(render=False)

        if self.assistant.active:
            self._refresh_stream_rows(len(self.assistant.text))
            self._reveal_all_stream_rows()

    async def replace_assistant_stream(self, text: str) -> None:
        """用 provider 最终正文替换尚未提交的当前流式正文。"""
        if self.runtime.turn_output_suppressed:
            self._discard_visible_output_state()
            if text:
                self.record_writer.write(sanitize_terminal_text(str(text)))
            return None
        self._cancel_stream_render()
        self._cancel_stream_resize()
        self._finish_assistant_filter(render=False)

        value = sanitize_terminal_text(str(text or ""))
        self.assistant.text = value
        self.assistant.boundary_pending = False
        self._assistant_filter.reset()
        self._reset_stream_state()

        if value:
            self._refresh_stream_rows(len(value))
            self._reveal_all_stream_rows()
        elif self.runtime.document.active_kind == "assistant":
            self.runtime.clear_active_renderable()

    async def record_hidden_output(self, text: str) -> None:
        """记录不直接展示的块状内容。"""
        if text:
            value = sanitize_terminal_text(text)
            self.assistant.discard_boundary()
            self.record_writer.write(value, block=True)

    async def append_assistant_metadata(
        self,
        text: typing.Optional[str],
    ) -> None:
        """提交正文后追加一项 assistant 元数据块。"""
        if not text:
            return None
        if self.runtime.turn_output_suppressed:
            self.record_writer.write(sanitize_terminal_text(text), block=True)
            return None
        self.assistant.discard_boundary()
        await self._commit_current()

        value = sanitize_terminal_text(text)
        self.record_writer.write(value, block=True)
        block = StyledBlock(plain_text=value.rstrip("\n"))
        self.runtime.append_block(
            FragmentBlock(styled_block_fragments(
                block,
            )),
            kind="assistant",
        )

    async def append_presentation_block(
        self,
        block: StyledBlock,
        *,
        block_kind: TuiBlockKind = "operation",
        transcript_block: StyledBlock | None = None,
        source: TranscriptCellSource | None = None,
        raw_text: str | None = None,
        display_renderer: WidthBlockRenderer | None = None,
        display_render_width: int | None = None
    ) -> None:
        """提交正文后追加一个结构化展示块。"""
        block = sanitize_styled_block(block)
        transcript_block = sanitize_styled_block(transcript_block or block)

        if not block.plain_text:
            return None

        if self.runtime.turn_output_suppressed:
            self._discard_visible_output_state()
            self.record_writer.write(block.plain_text, block=True)
            return None

        self.assistant.discard_boundary()
        await self._commit_current()
        self.record_writer.write(block.plain_text, block=True)

        self.runtime.append_block(
            styled_fragment_block(
                block,
                hyperlinks=self.runtime.hyperlinks_enabled,
            ),
            kind=block_kind,
            transcript_block=styled_fragment_block(
                transcript_block,
                hyperlinks=self.runtime.hyperlinks_enabled,
            ),
            source=source,
            raw_text=raw_text,
            display_renderer=display_renderer,
            display_render_width=display_render_width,
        )

    async def prepare_active_presentation(self) -> None:
        """提交当前工具和 assistant 正文，为新的动态展示保留当前位置。"""
        if self.runtime.turn_output_suppressed:
            return None
        self.computer.suspend()
        self.tool_calls.suspend()
        self.assistant.discard_boundary()
        await self._commit_current()

    async def _append_pending_separator(self, *, elapsed_sec: float | None) -> bool:
        if not self._had_work_activity or not self._needs_final_message_separator:
            return False

        await self._commit_current()
        with self.runtime.screen.visual_update():
            self.runtime.append_block(
                final_message_separator(elapsed_sec),
                kind="system",
            )
        self._needs_final_message_separator = False
        return True

    async def _commit_current(self) -> bool:
        """把当前动态内容提交为稳定 TUI 内容块并返回提交状态。"""
        if self.runtime.turn_output_suppressed:
            self._discard_visible_output_state()
            return False
        self._finish_assistant_filter(render=False)
        self._cancel_stream_render()
        self._cancel_stream_resize()

        if not self.assistant.active:
            self._assistant_filter.reset()
            self._reset_stream_state()
            if self.runtime.document.active_kind == "assistant":
                self.runtime.clear_active_renderable()
            self._assistant_visible_event = None
            return False

        text = self._pending_stream_text()
        if not text:
            if self.runtime.document.active_kind == "assistant":
                self.runtime.clear_active_renderable()
            self.assistant.clear()
            self._assistant_filter.reset()
            self._reset_stream_state()
            self._assistant_visible_event = None
            return True

        continuation = self._stream_committed_source_end > 0
        block, render_width = await self._render_final_snapshot(
            text,
            continuation=continuation,
        )

        with self.runtime.screen.visual_update():
            if self.runtime.document.active_block is None:
                self._notify_assistant_visible()
                self.runtime.set_active_renderable(
                    block,
                    kind="assistant",
                    raw_text=text,
                    stream_continuation=continuation,
                    gap_before=1 if continuation else None,
                )

            self.runtime.commit_active_renderable(
                block,
                raw_text=text,
                source_renderer=self._source_renderer(
                    continuation=continuation,
                ),
                source_render_width=render_width,
            )
        self.assistant.clear()
        self._assistant_filter.reset()
        self._reset_stream_state()
        self._assistant_visible_event = None

        return True

    def _discard_visible_output_state(self) -> None:
        """丢弃用户中断后不得重新上屏的本轮可变输出。"""
        self._cancel_stream_render()
        self._cancel_stream_resize()
        self.assistant.clear()
        self._assistant_filter.reset()
        self._reset_stream_state()
        self._assistant_visible_event = None
        if self.runtime.document.active_kind == "assistant":
            self.runtime.clear_active_renderable()

    async def _render_final_snapshot(
        self,
        text: str,
        *,
        continuation: bool,
    ) -> tuple[FragmentBlock, int]:
        """按稳定终端宽度生成最终正文块及其渲染宽度。"""
        render_width = self.terminal_width
        self._final_render_active = True
        try:
            block = await self._render_final_block(
                text,
                width=render_width,
                continuation=continuation,
            )

            current_width = self.terminal_width
            if current_width == render_width:
                return block, render_width

            return await self._render_final_block(
                text,
                width=current_width,
                continuation=continuation,
            ), current_width
        finally:
            self._final_render_active = False

    async def _render_final_block(
        self,
        text: str,
        *,
        width: int,
        continuation: bool,
    ) -> FragmentBlock:
        """把当前尚未提交的正文渲染为最终块。"""
        render = render_tui_assistant_markdown
        if len(text) < FINAL_RENDER_ASYNC_MIN_SIZE:
            return render(
                text,
                width,
                hyperlinks=self.runtime.hyperlinks_enabled,
                continuation=continuation,
                terminal_capabilities=self.runtime.terminal_capabilities,
            )

        return await asyncio.to_thread(
            render,
            text,
            width,
            hyperlinks=self.runtime.hyperlinks_enabled,
            continuation=continuation,
            terminal_capabilities=self.runtime.terminal_capabilities,
        )


if __name__ == '__main__':
    pass
