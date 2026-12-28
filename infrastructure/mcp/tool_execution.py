# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import functools
import time
import typing
from collections.abc import Mapping

from mcp import types as mcp_types

from agent.application.tools.execution import (
    ToolExecutionAdapter,
    ToolExecutionResult,
)
from agent.application.turns.context import ToolInvocation
from agent.application.views.contracts import PresentationSink
from agent.application.views.tool_execution import (
    show_tool_progress,
)
from agent.ports import McpSessionPort
from infrastructure.mcp.nested_tool_results import nested_tool_output
from infrastructure.mcp.tool_invocation import execute_tool
from infrastructure.mcp.tool_results import (
    normalize_call_tool_result,
    normalize_tool_fields,
)
from observability import (
    observe,
    observe_exception,
)


def _tool_result_data(fields: typing.Union[str, dict[str, typing.Any], typing.Any]) -> typing.Any:
    """从工具结果字段中提取结构化数据。"""
    if isinstance(fields, dict):
        return fields.get("data")
    return None


def _optional_nested_output(
    session: McpSessionPort,
    *,
    tool_name: str,
    result: mcp_types.CallToolResult,
    call_id: str,
) -> dict[str, typing.Any] | None:
    """为可成功回灌的结果生成嵌套输出，本地失败保留空值。"""
    try:
        return nested_tool_output(
            session,
            tool_name=tool_name,
            result=result,
            call_id=call_id,
        )
    except RuntimeError:
        return None


async def run_tool_step(
    session: McpSessionPort,
    *,
    presentation: PresentationSink,
    tools: list[dict[str, typing.Any]],
    invocation: ToolInvocation,
    pref_config: dict[str, typing.Any],
    enable_progress_notify: bool = False,
) -> ToolExecutionResult:
    """统一执行工具并处理结构化进度和结果增强。"""
    started_at = time.time()
    name = invocation.name

    observe(
        "tool.start",
        tool=name,
        call_id=invocation.call_id,
        turn_id=invocation.turn.turn_id,
        agent_id=invocation.turn.agent.agent_id,
        cid=invocation.turn.cid,
        sid=invocation.turn.sid,
    )

    try:
        result = await execute_tool(
            session,
            tools=tools,
            invocation=invocation,
            pref_config=pref_config,
            enable_progress_notify=enable_progress_notify,
            stream_callback=functools.partial(
                show_tool_progress,
                presentation,
                source="tool",
                tool_name=name,
            ),
        )
        ok = not result.isError

        normalized = normalize_call_tool_result(result)

        fields = normalized.fields
        if isinstance(fields.get("ok"), bool):
            ok = bool(fields["ok"])
        normalized = normalize_tool_fields(
            fields,
            ok=ok,
            display_fallback=normalized.display_text,
        )
        fields = normalized.fields
    except asyncio.CancelledError:
        observe(
            "tool.interrupted",
            level="WARNING",
            tool=name,
            call_id=invocation.call_id,
            turn_id=invocation.turn.turn_id,
            elapsed_ms=int((time.time() - started_at) * 1000),
        )
        raise
    except BaseException as error:
        observe_exception(
            "tool.failed",
            error,
            tool=name,
            call_id=invocation.call_id,
            turn_id=invocation.turn.turn_id,
            elapsed_ms=int((time.time() - started_at) * 1000),
        )
        raise

    cost_ms = int((time.time() - started_at) * 1000)

    observe(
        "tool.complete",
        tool=name,
        call_id=invocation.call_id,
        turn_id=invocation.turn.turn_id,
        ok=ok,
        elapsed_ms=cost_ms,
    )

    return ToolExecutionResult(
        ok=ok,
        fields=fields,
        text=normalized.display_text,
        data=_tool_result_data(fields),
        cost_ms=cost_ms,
        status="completed" if ok else "failed",
        nested_output=_optional_nested_output(
            session,
            tool_name=name,
            result=result,
            call_id=invocation.call_id,
        ),
    )


class McpToolExecutionAdapter(ToolExecutionAdapter):
    """通过 MCP 会话执行工具并向 Harness 返回稳定结果。"""

    async def execute(
        self,
        session: McpSessionPort,
        *,
        presentation: PresentationSink,
        tools: list[dict[str, typing.Any]],
        invocation: ToolInvocation,
        pref_config: Mapping[str, typing.Any],
        enable_progress_notify: bool = False,
    ) -> ToolExecutionResult:
        """执行带结构化进度和增强流程的工具调用。"""
        return await run_tool_step(
            session,
            presentation=presentation,
            tools=tools,
            invocation=invocation,
            pref_config=dict(pref_config),
            enable_progress_notify=enable_progress_notify,
        )


if __name__ == '__main__':
    pass
