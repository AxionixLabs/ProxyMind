# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import contextlib
import typing
from dataclasses import dataclass

from agent.adapters.protocol.native_agents import verified_child_reply
from agent.adapters.protocol.native_callbacks import Payload
from agent.application.views.builders.tools import (
    build_generic_tool_result_view,
    build_native_tool_result_view,
    build_tool_start_view,
)
from agent.application.views.progress import ProgressView
from agent.domain.tool_policy import CUA_REPL_JS_TOOL
from agent.ports import OutputSession
from agent.protocol.json_value import (
    freeze_json,
    thaw_object,
)

if typing.TYPE_CHECKING:
    from agent_runtime.generated.v2_all import (
        ThreadItem,
        WebSearchThreadItem,
    )

    from agent.adapters.protocol.native import NativeOutput


@dataclass(slots=True)
class CommandPreview:
    """按调用合并命令输出，完整输出仍由内核的命令完成条目提供。"""

    partial: str = ""
    latest: str = ""
    visible: str = ""
    next_update: float = 0
    pending: asyncio.Task[None] | None = None

    async def append(self, output: OutputSession, item_id: str, delta: str) -> None:
        """跨增量拼接当前行，首帧立即展示，后续在限频窗口结束时补上最新行。"""
        chunk = (self.partial + delta[-512:])[-512:]
        lines = chunk.splitlines()
        self.partial = lines[-1] if lines and not chunk.endswith(("\r", "\n")) else ""
        for line in reversed(lines):
            # 保留完整转义序列供终端过滤器识别，单独删除 ESC 会留下可见的颜色参数。
            text = line.strip()
            if text:
                self.latest = text
                break
        if self.pending is not None:
            if not self.pending.done():
                return
            self.pending.result()
            self.pending = None
        if self.latest == self.visible:
            return
        if asyncio.get_running_loop().time() >= self.next_update:
            await self._publish(output, item_id)
        else:
            self.pending = asyncio.create_task(self._refresh(output, item_id))

    async def _publish(self, output: OutputSession, item_id: str) -> None:
        """只发布当前调用的临时预览，不写入转录。"""
        self.next_update = asyncio.get_running_loop().time() + 0.25
        self.visible = self.latest
        await output.presentation.emit(ProgressView(self.visible, "tool", "exec_command", item_id))

    async def _refresh(self, output: OutputSession, item_id: str) -> None:
        """同一调用只保留一个定时任务，展示期间到达的内容顺延。"""
        while self.latest != self.visible:
            await asyncio.sleep(max(0, self.next_update - asyncio.get_running_loop().time()))
            if self.latest != self.visible:
                await self._publish(output, item_id)

    async def close(self) -> None:
        """命令或轮次结束后撤销尚未展示的预览。"""
        if self.pending is not None:
            self.pending.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.pending
            self.pending = None


def _web_search(item: WebSearchThreadItem) -> tuple[Payload, str]:
    """仅提取内核公开的搜索动作和目标，结果载荷不进入工具记录。"""
    from agent_runtime.generated.v2_all import (
        FindInPageWebSearchAction,
        OpenPageWebSearchAction,
        SearchWebSearchAction,
    )

    action = item.action.root if item.action else None
    arguments: Payload = {}
    if isinstance(action, (OpenPageWebSearchAction, FindInPageWebSearchAction)):
        arguments["action"] = action.type
        if action.url:
            arguments["url"] = action.url
        if isinstance(action, FindInPageWebSearchAction) and action.pattern:
            arguments["pattern"] = action.pattern
            return arguments, f"'{action.pattern}'" + (f" in {action.url}" if action.url else "")
        return arguments, action.url or item.query
    if isinstance(action, SearchWebSearchAction) and action.queries:
        arguments["queries"] = list(action.queries)
        return arguments, ", ".join(action.queries)
    query = action.query if isinstance(action, SearchWebSearchAction) and action.query else item.query
    if query:
        arguments["query"] = query
    return arguments, query


async def project_tool(sink: NativeOutput, event: ThreadItem, *, completed: bool) -> None:
    """按调用身份配对内核工具条目，实时通知与轮末缺失补写共用同一次提交。"""
    from agent_runtime.generated.v2_all import (
        CollabAgentToolCallThreadItem,
        CommandExecutionSource,
        CommandExecutionThreadItem,
        DynamicToolCallThreadItem,
        FileChangeThreadItem,
        ImageViewThreadItem,
        InputTextDynamicToolCallOutputContentItem,
        McpToolCallThreadItem,
        SubAgentActivityThreadItem,
        WebSearchThreadItem,
    )

    item = event.root
    arguments: Payload = {}
    data: Payload = {}
    text = ""
    duration = None
    if isinstance(item, CommandExecutionThreadItem):
        name = "exec_command"
        if completed:
            if sink.terminal_wait and sink.terminal_wait[0] == item.id:
                await sink.end_terminal_wait()
            sink.pending_commands.pop(item.id, None)
            preview = sink.commands.pop(item.id, None)
            if preview is not None:
                await preview.close()
        elif item.process_id and item.id not in sink.tool_results:
            sink.pending_commands[item.id] = item.process_id
        arguments = {"command": item.command, "cwd": str(item.cwd)}
        duration = item.duration_ms
        text = item.aggregated_output or ""
        data = {"output": text, "exit_code": item.exit_code}
        if item.source is CommandExecutionSource.user_shell:
            data["source"] = "userShell"
    elif isinstance(item, WebSearchThreadItem):
        name = "web_search"
        arguments, text = _web_search(item)
    elif isinstance(item, ImageViewThreadItem):
        name = "view_image"
        text = item.path.root
        arguments = {"path": text}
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
        if completed and agent_status == "completed" and item.id not in sink.tool_results:
            reply = await verified_child_reply(sink.source_thread, item.agent_thread_id, item.agent_turn_id)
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
        if isinstance(item, McpToolCallThreadItem) and item.server == "cua_repl" and item.tool in {"js", "js_reset"}:
            name = f"cua_repl_{item.tool}"
            sink.sky_used = True
        duration = item.duration_ms
        if isinstance(item.arguments, dict):
            arguments = thaw_object(freeze_json(item.arguments, field_name="arguments"), field_name="arguments")
        if isinstance(item, DynamicToolCallThreadItem):
            if sink.host is not None:
                name = sink.host.display_name(name)
            parts = item.content_items or ()
            text = "\n".join(
                part.root.text for part in parts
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
    if item.id in sink.tool_results:
        return
    payload: Payload = {"name": name, "arguments": arguments, "call_id": item.id}
    if item.id not in sink.tool_starts:
        sink.tool_starts.add(item.id)
        await sink.activity.tool_started(item.id, "builtin", name=name)
        sink.transcript.append("tool.started", actor="tool", payload=dict(payload))
        if not isinstance(item, ImageViewThreadItem):
            await sink.output.presentation.emit(build_tool_start_view(name, arguments, call_id=item.id))
    if not completed:
        return
    sink.tool_results.add(item.id)
    status = (
        "completed" if isinstance(item, (SubAgentActivityThreadItem, WebSearchThreadItem, ImageViewThreadItem))
        else item.status.value
    )
    ok = status == "completed"
    if isinstance(item, DynamicToolCallThreadItem) and item.success is False:
        ok = False
    if isinstance(item, CommandExecutionThreadItem) and item.exit_code not in (None, 0):
        ok = False
    javascript = isinstance(item, McpToolCallThreadItem) and name == CUA_REPL_JS_TOOL
    if javascript:
        data = {"output" if ok else "error": text}
    payload.update({
        "ok": ok, "status": status, "duration_ms": duration,
        "result": {"ok": ok, "text": text, "data": data, "attachments": []},
    })
    sink.transcript.append("tool.completed" if ok else "tool.failed", actor="tool", payload=payload)
    if isinstance(item, CommandExecutionThreadItem) or javascript:
        view = build_native_tool_result_view(
            name, arguments, ok=ok, data=data, cost_ms=duration, call_id=item.id, text=text,
            declined=status == "declined",
        )
    else:
        view = build_generic_tool_result_view(
            name, text, ok=ok, call_id=item.id, arguments=arguments,
            status="declined" if status == "declined" else None,
        )
    await sink.output.presentation.emit(view)
    await sink.activity.tool_completed_and_wait(item.id, "builtin", name=name)


if __name__ == '__main__':
    pass
