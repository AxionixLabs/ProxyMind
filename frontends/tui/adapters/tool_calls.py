# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import (
    dataclass,
    field,
    replace,
)
from functools import partial

from prompt_toolkit.utils import get_cwidth

from agent.application.views.tool_display import (
    ToolDisplayKind,
    tool_display_spec,
)
from agent.application.views.tools import (
    GenericToolResultView,
    NativeToolResultView,
    ToolStartView,
)
from agent.ports.presentation import StyledBlock
from frontends.terminal.highlighting import (
    SyntaxTheme,
    resolve_syntax_theme,
)
from frontends.terminal.renderers.call import (
    ToolCallSnapshot,
    call_raw_text,
    call_transcript,
    render_call_snapshot,
)
from frontends.tui.core.document import (
    TranscriptBlock,
    WidthBlockRenderer,
)
from frontends.tui.core.models import FragmentBlock
from frontends.tui.core.status_frames import render_tool_indicator_at_width
from frontends.tui.core.styles import styled_fragment_block
from frontends.tui.rendering.fragments import with_transcript_hint

if typing.TYPE_CHECKING:
    from .output import TuiOutputControl


def uses_inline_call(view: ToolStartView | GenericToolResultView | NativeToolResultView) -> bool:
    """为实时展示和历史回放选择同一种单条调用布局。"""
    spec = tool_display_spec(view.name)
    return spec.two_stage and (
        (spec.kind is ToolDisplayKind.GENERIC and isinstance(view, (ToolStartView, GenericToolResultView)))
        or (spec.kind is ToolDisplayKind.JAVASCRIPT and isinstance(view, (ToolStartView, NativeToolResultView)))
    )


def render_call_fragment(
    snapshot: ToolCallSnapshot, width: int, *,
    key_label: str = "", syntax_theme: SyntaxTheme = SyntaxTheme.ANSI,
) -> FragmentBlock:
    """按当前宽度重建单笔调用的显示摘要。"""
    block = render_call_snapshot(
        snapshot, terminal_width=width, measure_width=get_cwidth, syntax_theme=syntax_theme,
    )
    if key_label:
        block = with_transcript_hint(block, key_label, terminal_width=width)
    return styled_fragment_block(block)


@dataclass(slots=True)
class _CallEntry:
    """持有一笔调用的展示快照和原位提交目标。"""

    snapshot: ToolCallSnapshot
    key_label: str
    syntax_theme: SyntaxTheme
    target: TranscriptBlock | None = None
    transcript: FragmentBlock = field(init=False)
    transcript_text: str = field(init=False)
    raw: str = field(init=False)
    renderer: WidthBlockRenderer = field(init=False)
    width: int = -1
    display: FragmentBlock | None = None

    def __post_init__(self) -> None:
        """缓存不随动画帧变化的完整载荷。"""
        self.update(self.snapshot)

    def update(self, snapshot: ToolCallSnapshot) -> None:
        """只在调用事实变化时序列化完整记录。"""
        self.snapshot = snapshot
        self.transcript_text = call_transcript(snapshot)
        self.transcript = styled_fragment_block(StyledBlock(plain_text=self.transcript_text))
        self.raw = call_raw_text(snapshot)
        self._reset_display()

    def park(self) -> None:
        """仅改变等待结果的展示状态，不重新序列化原始调用。"""
        if self.snapshot.pending and not self.snapshot.awaiting_result:
            self.snapshot = replace(self.snapshot, awaiting_result=True)
            self._reset_display()

    def _reset_display(self) -> None:
        """调用事实或展示阶段变化时失效当前静态布局。"""
        self.renderer = partial(
            render_call_fragment, self.snapshot, key_label=self.key_label,
            syntax_theme=self.syntax_theme,
        )
        self.width = -1
        self.display = None

    def render_at(self, width: int) -> FragmentBlock:
        """缓存当前宽度的静态摘要，动画帧仅替换指示符。"""
        if self.display is None or self.width != width:
            self.display = self.renderer(width)
            self.width = width
        return self.display


class ToolCallPresentation:
    """在一个 OutputSession 内按调用身份更新普通工具记录。

    动态尾部只属于当前调用；正文交接后保留稳定目标以接收迟到结果。
    本类只持有展示投影，动画和真实终态均由既有活动所有者提供。
    """

    def __init__(self, output: "TuiOutputControl") -> None:
        """绑定输出所有者并创建仅限当前回合的调用索引。"""
        self.output = output
        self._calls: dict[str, _CallEntry] = {}
        self._active: _CallEntry | None = None
        self._last_frame: FragmentBlock | None = None
        self._terminal = False

    def command_progress(self, call_id: str, text: str) -> None:
        """只更新前台命令的临时预览，完整输出由终态统一提交。"""
        entry = self._active
        if self._terminal or entry is None or not entry.snapshot.pending:
            return
        view = entry.snapshot.view
        if view.call_id != call_id or view.name != "exec_command":
            return
        lines = text.rstrip().splitlines()
        if lines:
            entry.update(replace(entry.snapshot, progress=lines[-1]))
            self.render(None)

    def has_file_change(self, call_id: str = "") -> bool:
        """判断本轮是否已有承载文件差异的工具记录。"""
        if call_id:
            entry = self._calls.get(call_id)
            return entry is not None and entry.snapshot.view.name == "file_change"
        return any(entry.snapshot.view.name == "file_change" for entry in self._calls.values())

    async def emit(self, view: ToolStartView | GenericToolResultView | NativeToolResultView) -> None:
        """配对正式调用身份；重复事件不重开已经完成的记录。"""
        if not view.call_id:
            raise ValueError("inline tool presentation requires call_id")
        if self._terminal:
            return
        entry = self._calls.get(view.call_id)
        if entry is not None:
            if entry.snapshot.view.name != view.name:
                raise ValueError("tool presentation identity was reused")
            if not entry.snapshot.pending or isinstance(view, ToolStartView):
                return
            if tool_display_spec(view.name).kind is ToolDisplayKind.JAVASCRIPT:
                view = replace(view, arguments={**entry.snapshot.view.arguments, **view.arguments})
            elif not view.arguments:
                view = replace(view, arguments=dict(entry.snapshot.view.arguments))
            entry.update(ToolCallSnapshot(view))
        else:
            await self.output.prepare_active_presentation()
            if self._terminal:
                return
            entry = _CallEntry(
                ToolCallSnapshot(view), self.output.runtime.keymap.open_transcript_label,
                resolve_syntax_theme(self.output.runtime.terminal_capabilities),
            )
            self._calls[view.call_id] = entry
            self._active = entry
        # 追加式记录无法原位改写。脚本的完整记录包含源码，等结果或观察结束再写一次。
        if not isinstance(view, ToolStartView) or tool_display_spec(view.name).kind is not ToolDisplayKind.JAVASCRIPT:
            self.output.record_presentation_block(entry.transcript_text)
        if self._active is entry:
            self._last_frame = None
        if isinstance(view, (GenericToolResultView, NativeToolResultView)):
            self._commit(entry)
            self.output.note_work_activity()
        else:
            self.render(None)
        self.output.runtime.activity.bind_tool_renderer(self)

    def render(self, phase: float | None, *, tool_id: str = "", reviewing: bool = False) -> bool:
        """只在调用仍待结果时消费当前前景帧；暂停时保持静态标记。"""
        if self._terminal:
            return False
        entry = self._active
        runtime = self.output.runtime
        if runtime.turn_output_suppressed:
            # 隐藏旧调用后仍消费它的前景槽，避免备用标题在权威终态前重现。
            return tool_id in self._calls
        matching = self._calls.get(tool_id)
        # 已交接的调用由稳定正文表达等待状态；迟到的活动事件不重建副标题。
        consumed_stable = bool(
            phase is not None and matching is not None and matching is not entry
            and (not matching.snapshot.pending or matching.target is not None)
        )
        if entry is None or not entry.snapshot.pending:
            return consumed_stable
        if runtime.document.active_block is not None and runtime.document.active_source is not entry.snapshot.view:
            return consumed_stable
        block = entry.render_at(self.output.terminal_width)
        owns_activity = tool_id == entry.snapshot.view.call_id
        if self.output.animate and self.output.terminal_width >= 4:
            fragments = list(block.fragments)
            if fragments and fragments[0][1] == "•":
                if owns_activity and phase is not None:
                    fragments[0] = runtime.activity.breathing_indicator()
                elif self._last_frame is not None:
                    fragments[0] = self._last_frame.fragments[0]
            block = FragmentBlock(tuple(fragments))
        if block != self._last_frame:
            runtime.set_active_renderable(
                block, kind="operation", source=entry.snapshot.view,
                transcript_block=entry.transcript,
                raw_text=entry.raw, display_renderer=partial(
                    render_tool_indicator_at_width, entry.renderer,
                    indicator_style=block.fragments[0][0],
                ),
                display_render_width=self.output.terminal_width,
            )
            self._last_frame = block
        return owns_activity or consumed_stable

    def _commit(self, entry: _CallEntry) -> None:
        """以同一视觉事务更新活动尾部或已经提交的原始位置。"""
        runtime = self.output.runtime
        snapshot = entry.snapshot
        # 已提交记录仍可原位补齐结果，撤下的活动尾部不得重新上屏。
        if (
            runtime.turn_output_suppressed
            and entry.target is None
            and runtime.document.active_source is not snapshot.view
        ):
            return
        block = entry.render_at(self.output.terminal_width)
        if entry.target is not None:
            runtime.replace_stable_renderable(
                entry.target, block, transcript_block=entry.transcript, source=snapshot.view,
                raw_text=entry.raw, display_renderer=entry.renderer,
                display_render_width=self.output.terminal_width,
                transcript_stable=not snapshot.pending,
            )
        elif self._active is entry:
            if runtime.document.active_block is None:
                runtime.set_active_renderable(block, kind="operation", source=snapshot.view)
            context = self.output.surface_context
            entry.target = runtime.commit_active_renderable(
                block, transcript_block=entry.transcript, source=snapshot.view,
                raw_text=entry.raw, display_renderer=entry.renderer,
                display_render_width=self.output.terminal_width,
                stable_id=f"tool:{context.surface_id if context is not None else ''}:{snapshot.view.call_id}",
                transcript_stable=not snapshot.pending,
            )
        if self._active is entry:
            self._active = None
            self._last_frame = None

    def suspend(self) -> None:
        """让出动态尾部，保留未完成调用的原位更新目标。"""
        if self.output.runtime.turn_output_suppressed:
            return
        if self._active is not None:
            self._active.park()
            self._commit(self._active)

    def confirm_background(self, call_ids: tuple[str, ...]) -> None:
        """只将内核确认留在后台的命令原位改为已转入后台。"""
        for call_id in call_ids:
            entry = self._calls.get(call_id)
            if entry is None or not entry.snapshot.pending or entry.snapshot.view.name != "exec_command":
                continue
            entry.update(replace(entry.snapshot, observation_ended="background", awaiting_result=False))
            self._commit(entry)

    def finish(self, status: str = "") -> None:
        """收束当前会话；没有结果的调用仅标记观察结束。"""
        if self._terminal:
            return
        self._terminal = True
        try:
            with self.output.runtime.screen.visual_update():
                for entry in self._calls.values():
                    if entry.snapshot.pending:
                        entry.update(replace(
                            entry.snapshot,
                            observation_ended="interrupted" if status in {"interrupted", "cancelled"} else "unconfirmed",
                            awaiting_result=False,
                        ))
                        if tool_display_spec(entry.snapshot.view.name).kind is ToolDisplayKind.JAVASCRIPT:
                            self.output.record_presentation_block(entry.transcript_text)
                        self._commit(entry)
        finally:
            self._active = None
            self._last_frame = None
            self.output.runtime.activity.unbind_tool_renderer(self)


if __name__ == '__main__':
    pass
