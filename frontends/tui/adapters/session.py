# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from agent.ports import (
    OutputSession,
    OutputSurfaceContext,
)
from frontends.terminal.renderers.lifecycle import render_compaction_interrupted
from frontends.tui.core.styles import styled_fragment_block
from frontends.tui.runtime.turn_surface import (
    SurfaceProjection,
    TuiTurnSurfaceCoordinator,
)
from .content import TuiContentSink
from .output import TuiOutputControl
from .presentation import TuiPresentationSink
from ..core.runtime import TuiRuntime


def create_tui_output_session(
    log_file: str,
    *,
    context: OutputSurfaceContext,
    animate: bool = True,
    runtime: TuiRuntime,
) -> OutputSession:
    """创建持久终端 TUI 对应的单轮输出会话。"""
    activity = TuiTurnSurfaceCoordinator(
        context,
        lambda projection: _apply_surface_projection(runtime, projection, animated=animate),
        apply_immediate_projection=(
            lambda projection: _apply_immediate_surface_projection(
                runtime,
                projection,
            )
        ),
    )
    control = TuiOutputControl(
        log_file,
        runtime=runtime,
        activity=activity,
        surface_context=context,
        assistant_visible=activity.emit_assistant_visible,
        animate=animate,
    )
    presentation = TuiPresentationSink(control)
    return OutputSession(
        context=context,
        control=control,
        activity=activity,
        content=TuiContentSink(
            control,
            before_assistant_output=(
                presentation.flush_terminal_waits_before_assistant_output
            ),
            surface_context=context,
        ),
        presentation=presentation,
    )


async def _apply_surface_projection(
    runtime: TuiRuntime,
    projection: SurfaceProjection,
    *,
    animated: bool = True,
) -> None:
    """把单一 Turn 表面投影提交给现有前景活动槽。"""
    if runtime.turn_output_suppressed:
        return None
    if runtime.submission_wait_pending:
        if not projection.visible and projection.hidden_wait_timing == "continue":
            return None
        runtime.adopt_submission_wait()
    if not projection.visible:
        with runtime.screen.visual_update():
            if projection.terminal_status:
                runtime.activity.finish_tool_presentations(projection.terminal_status)
            if projection.compaction_interrupted:
                with runtime.activity_handoff("wait", preserve_title_anchor=True):
                    runtime.append_block(styled_fragment_block(render_compaction_interrupted()), kind="notice")
            if projection.hidden_wait_timing == "pause":
                runtime.activity.pause_wait()
            elif projection.hidden_wait_timing == "continue":
                runtime.activity.hide_wait()
            else:
                runtime.activity.finish_wait()
        return None

    await runtime.activity.show_turn_surface(
        projection.indicator,
        title=projection.title,
        detail=projection.detail,
        tool_id=projection.tool_id,
        model_wait=projection.model_wait,
        animated=animated,
        compaction_started_at=projection.compaction_started_at,
        compaction_identity=projection.compaction_identity,
    )


def _apply_immediate_surface_projection(
    runtime: TuiRuntime,
    projection: SurfaceProjection,
) -> None:
    """在正文画布事务内同步释放活动区域。"""
    if projection.visible:
        raise ValueError("immediate surface projection must be hidden")
    if runtime.turn_output_suppressed:
        return None
    runtime.adopt_submission_wait()
    if projection.hidden_wait_timing == "pause":
        changed = runtime.activity.pause_wait()
    elif projection.hidden_wait_timing == "continue":
        changed = runtime.activity.hide_wait()
    else:
        changed = runtime.activity.finish_wait()
    if changed:
        runtime.screen.synchronize_next_render()


if __name__ == '__main__':
    pass
