# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from agent.ports import (
    AssistantOutputBoundary,
    AssistantPresentationSuperseded,
    AssistantResponseSuperseded,
    AssistantSegmentCompleted,
    AssistantTextPhase,
    AssistantTextDelta,
    AssistantVisible,
    ContentOutput,
    ContentSink,
    OutputSurfaceContext,
    ResponseIdentity,
    SourcesOutput,
)
from frontends.output.source_text import render_sources_text
from .output import TuiOutputControl


class TuiContentSink(ContentSink):
    """把结构化正文写入持久 TUI。"""

    def __init__(
        self,
        output: TuiOutputControl,
        *,
        before_assistant_output: (
            typing.Callable[[], typing.Awaitable[None]] | None
        ) = None,
        surface_context: OutputSurfaceContext,
    ) -> None:
        """绑定持久终端界面的输出控制器。"""
        self.output = output
        self._before_assistant_output = before_assistant_output
        self._surface_context = surface_context
        self._completed_item_ids: set[tuple[str, str]] = set()

    async def _flush_before_assistant_output(self) -> None:
        """在任何可见 assistant 内容提交前结算后台终端等待。"""
        if self._before_assistant_output is not None:
            await self._before_assistant_output()

    async def emit(self, output: ContentOutput) -> None:
        """发送 assistant 增量或来源展示块。"""
        if isinstance(output, AssistantTextDelta):
            item_key = (output.identity.turn_id, output.item_id)
            if output.item_id and item_key in self._completed_item_ids:
                return None
            await self._flush_before_assistant_output()
            await self.output.append_assistant_delta(
                output.text,
                visible=self._visibility_event(
                    output.identity,
                    output.item_id,
                    phase=output.phase,
                ),
            )
            return None
        if isinstance(output, AssistantSegmentCompleted):
            item_key = (output.identity.turn_id, output.item_id)
            if output.item_id and item_key in self._completed_item_ids:
                return None
            if output.item_id:
                self._completed_item_ids.add(item_key)
            await self._flush_before_assistant_output()
            await self.output.prepare_assistant_output()
            visible = self._visibility_event(
                output.identity,
                output.item_id,
                phase=output.phase,
            )
            if visible is not None:
                self.output.bind_assistant_visibility(visible)
            if output.final_text is not None:
                replace = getattr(self.output, "replace_assistant_stream", None)
                if callable(replace):
                    await replace(output.final_text)
            await self.output.settle_stream()
            self.output.mark_stream_boundary()
            return None
        if isinstance(output, AssistantOutputBoundary):
            await self._flush_before_assistant_output()
            await self.output.prepare_external_output()
            return None
        if isinstance(output, (
                AssistantPresentationSuperseded,
                AssistantResponseSuperseded,
        )):
            await self._flush_before_assistant_output()
            await self.output.supersede_assistant_presentation()
            return None
        if isinstance(output, SourcesOutput):
            await self._flush_before_assistant_output()
            await self.output.append_assistant_metadata(
                render_sources_text(output.sources)
            )
            return None
        raise TypeError(f"Unsupported TUI content output: {type(output).__name__}")

    def _visibility_event(
        self,
        identity: ResponseIdentity,
        item_id: str,
        *,
        phase: AssistantTextPhase | None,
    ) -> AssistantVisible | None:
        """创建在旧正文提交完成后绑定到下一次上屏的 Item 身份。"""
        context = self._surface_context
        if not item_id:
            return None
        return AssistantVisible(
            surface_id=context.surface_id,
            turn_id=context.turn_id,
            identity=identity,
            item_id=item_id,
            phase=phase,
        )


if __name__ == '__main__':
    pass
