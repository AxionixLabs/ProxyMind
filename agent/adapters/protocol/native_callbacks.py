# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import typing
import uuid
from dataclasses import (
    dataclass,
    field,
)
from pathlib import Path

from agent.application.mcp.elicitation import (
    elicitation_form,
    elicitation_text,
)
from agent.application.tools.catalog import meta_for_tool
from agent.application.tools.javascript import (
    JS_REPL_TOOL_NAMES,
    NESTED_PROCESS_TOOLS,
)
from agent.application.tools.media import VIEW_IMAGE_TOOL
from agent.application.turns.context import (
    ToolInvocation,
    TurnContext,
)
from agent.domain.mcp_elicitation import (
    ElicitationField,
    ElicitationRequest,
    McpInvocation,
)
from agent.harness.tools.client_calls import ClientToolCallRunner
from agent.ports.mcp_elicitation import McpElicitationHandler
from agent.protocol.json_value import ThawedJsonValue

if typing.TYPE_CHECKING:
    from agent_runtime.generated.v2_all import FileChangeThreadItem

Payload = dict[str, ThawedJsonValue]
_HOST_ENTRY_TOOLS = JS_REPL_TOOL_NAMES | {"computer"}
_NESTED_ONLY_TOOLS = NESTED_PROCESS_TOOLS | {VIEW_IMAGE_TOOL}


def _local_tool(meta: ThawedJsonValue) -> bool:
    """只允许本地注册表提供桌面、脚本及其嵌套能力。"""
    return (
        isinstance(meta, dict) and meta.get("client_builtin") is True
        and not meta.get("external") and not meta.get("service")
    )


def _function_name(name: str) -> str:
    """避开内核 MCP 保留名，并满足兼容模型的函数名字符及长度限制。"""
    value = name
    if value != "mcp" and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value):
        return value
    prefix = re.sub(r"[^a-zA-Z0-9_-]", "_", value)[:47]
    return f"{prefix}_{hashlib.sha256(name.encode('utf-8')).hexdigest()[:16]}"


def host_tools(tools: typing.Iterable[Payload]) -> dict[str, Payload]:
    """导出桌面、脚本和业务工具，顶层命令与文件操作由内核执行。"""
    result: dict[str, Payload] = {}
    for tool in tools:
        name, schema, meta = tool.get("name"), tool.get("inputSchema"), tool.get("meta")
        if not isinstance(name, str) or not name or name != name.strip() or not isinstance(schema, dict):
            continue
        if name.startswith("mcp__") or name in _NESTED_ONLY_TOOLS:
            continue
        if name in _HOST_ENTRY_TOOLS:
            if not _local_tool(meta):
                continue
        elif not isinstance(meta, dict) or meta.get("external") or meta.get("service") is not True:
            continue
        if name in result:
            raise ValueError(f"重复的宿主工具 {name}")
        result[name] = {
            "type": "function", "name": _function_name(name),
            "description": str(tool.get("description") or name), "inputSchema": schema,
        }
    return result


def host_catalog(tools: list[Payload], exported: dict[str, Payload]) -> list[Payload]:
    """保留扩展的审批元数据，脚本启用时额外开放受限嵌套工具。"""
    allowed: list[Payload] = []
    nested = "js_repl" in exported
    for tool in tools:
        name, meta = tool.get("name"), tool.get("meta")
        if not isinstance(name, str) or (name in _HOST_ENTRY_TOOLS and not _local_tool(meta)):
            continue
        if name in exported or (nested and name in _NESTED_ONLY_TOOLS and _local_tool(meta)):
            allowed.append(tool)
    return allowed


def _permission_profiles(raw: ThawedJsonValue) -> tuple[Payload, Payload] | None:
    """从同一组绝对路径生成审批展示与内核授权，拒绝不能完整展示的规则。"""
    if not isinstance(raw, dict) or raw.keys() - {"network", "fileSystem"}:
        return None
    display: Payload = {}
    grant: Payload = {}
    network = raw.get("network")
    if network is not None:
        if not isinstance(network, dict) or set(network) != {"enabled"} or network["enabled"] is not True:
            return None
        display["network"] = {"enabled": True}
        grant["network"] = {"enabled": True}
    files = raw.get("fileSystem")
    if files is not None:
        if not isinstance(files, dict) or files.keys() - {"entries", "read", "write", "globScanMaxDepth"}:
            return None
        if files.get("globScanMaxDepth") is not None:
            return None
        # 与内核反序列化规则一致，entries 存在时忽略冗余的 read/write 根目录。
        entries = files.get("entries")
        if entries is None:
            entries = []
            for access in ("read", "write"):
                paths = files.get(access)
                if paths is None:
                    continue
                if not isinstance(paths, list):
                    return None
                for path in paths:
                    entries.append({"access": access, "path": {"type": "path", "path": path}})
        if not isinstance(entries, list):
            return None
        visible: list[ThawedJsonValue] = []
        validated: list[ThawedJsonValue] = []
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"access", "path"}:
                return None
            access, target = entry["access"], entry["path"]
            if access not in ("read", "write") or not isinstance(target, dict):
                return None
            if set(target) != {"type", "path"} or target["type"] != "path":
                return None
            path = target["path"]
            if not isinstance(path, str) or not path.isprintable() or path != path.strip() or not Path(path).is_absolute():
                return None
            visible.append({"access": access, "path": path})
            validated.append({"access": access, "path": {"type": "path", "path": path}})
        if visible:
            display["file_system"] = {"entries": visible}
            grant["fileSystem"] = {"entries": validated}
    return (display, grant) if grant else None


@dataclass(slots=True)
class HostCallbacks:
    """绑定单轮工具快照和交互端口，拒绝未声明的请求。"""

    context: TurnContext
    tools: dict[str, Payload]
    preferences: Payload
    elicitation: McpElicitationHandler | None
    runner: ClientToolCallRunner | None = None
    active_turn: tuple[str, str] | None = field(default=None, init=False)
    _names: dict[str, str] = field(default_factory=dict, init=False)
    _changes: dict[tuple[str, str, str], FileChangeThreadItem] = field(default_factory=dict, init=False)
    _changed: asyncio.Condition = field(default_factory=asyncio.Condition, init=False)

    def __post_init__(self) -> None:
        """冻结本轮唯一映射，拒绝别名冲突和未实际登记的名称。"""
        for name, spec in self.tools.items():
            function = spec.get("name")
            if not isinstance(function, str) or not function or function in self._names:
                raise ValueError(f"宿主工具函数名无效或冲突 {name}")
            self._names[function] = name

    def display_name(self, function: str) -> str:
        """仅将当前轮次已发布的动态函数还原为宿主工具名。"""
        return self._names.get(function, function)

    async def file_change(
        self, thread_id: str, turn_id: str, item: FileChangeThreadItem, *, completed: bool,
    ) -> None:
        """只在文件操作存续期间保留内核发布的变更，以线程、轮次和操作三项定位。"""
        key = (thread_id, turn_id, item.id)
        async with self._changed:
            if completed:
                self._changes.pop(key, None)
            else:
                self._changes[key] = item
                self._changed.notify_all()

    async def _patch_details(self, params: Payload, item_id: str) -> Payload | None:
        """审批回调与通知在不同队列，等待匹配的差异，缺失时拒绝盲批。"""
        thread_id, turn_id = params.get("threadId"), params.get("turnId")
        if not isinstance(thread_id, str) or not thread_id or not isinstance(turn_id, str) or not turn_id:
            return None
        key = (thread_id, turn_id, item_id)
        try:
            async with asyncio.timeout(5), self._changed:
                await self._changed.wait_for(lambda: key in self._changes)
                changes = self._changes[key].changes
        except TimeoutError:
            return None
        paths: list[ThawedJsonValue] = []
        lines: list[str] = []
        for change in changes:
            kind = change.kind.root
            paths.append(change.path)
            if kind.type == "update":
                if kind.move_path:
                    paths.append(kind.move_path)
                lines.extend((f"*** Update File: {change.path}", change.diff))
            else:
                action, prefix = ("Add", "+") if kind.type == "add" else ("Delete", "-")
                lines.append(f"*** {action} File: {change.path}")
                lines.extend(prefix + line for line in change.diff.splitlines())
        return {"files": paths, "patch": "\n".join(lines)} if paths else None

    async def answer(self, method: str, params: Payload) -> Payload:
        """在当前事件循环等待工具、用户输入和最小范围的一次性审批。"""
        if method == "item/tool/call":
            return await self._call(params)
        if method == "item/tool/requestUserInput":
            return await self._ask(params)
        if method == "mcpServer/elicitation/request":
            return await self._mcp_form(params)
        if method == "item/permissions/requestApproval":
            return await self._permissions(params)
        coordinator = self.context.approval_coordinator
        item = params.get("itemId")
        if (
            coordinator is None or self.context.permissions.approval_policy == "never"
            or not isinstance(item, str) or not item
            or method not in {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}
        ):
            return {"decision": "decline"}
        patch = method == "item/fileChange/requestApproval"
        key = f"{self.context.turn_id}-{item}"
        approval: Payload = {
            "id": key, "request_id": key, "call_id": item,
            "tool": "apply_patch" if patch else "exec_command",
            "arguments": dict(params), "category": "patch" if patch else "exec",
            "command": str(params.get("command") or params.get("grantRoot") or ""),
            "reason": str(params.get("reason") or "本地执行请求额外权限"),
            "cwd": str(params.get("cwd") or self.context.cwd),
            "risk": "local_policy", "environment": "host",
        }
        if patch:
            details = await self._patch_details(params, item)
            if details is None:
                return {"decision": "decline"}
            approval.update(details)
        outcome = await coordinator.request_outcome(approval)
        decision = outcome.decision
        return {"decision": decision if decision in ("accept", "acceptForSession", "cancel") else "decline"}

    async def _permissions(self, params: Payload) -> Payload:
        """只回传用户明确批准的范围，授权状态和过期由内核管理。"""
        denied: Payload = {"permissions": {}, "scope": "turn"}
        coordinator = self.context.approval_coordinator
        item = params.get("itemId")
        if (
            coordinator is None or self.context.permissions.approval_policy == "never"
            or not isinstance(item, str) or not item.strip()
        ):
            return denied
        profiles = _permission_profiles(params.get("permissions"))
        if profiles is None:
            return denied
        display, grant = profiles
        key = f"{self.context.turn_id}-{item}"
        environment = str(params.get("environmentId") or "")
        reason = str(params.get("reason") or "")
        outcome = await coordinator.request_outcome({
            "id": key, "request_id": key, "call_id": item, "turn_id": self.context.turn_id,
            "kind": "request_permissions", "tool": "request_permissions",
            "arguments": {"permissions": display, "reason": reason, "environment_id": environment},
            "permissions": display, "reason": reason, "environment_id": environment,
            "cwd": str(params.get("cwd") or self.context.cwd),
            "available_decisions": ["grantForTurn", "grantForTurnWithStrictAutoReview", "grantForSession", "decline"],
        })
        decision = outcome.decision
        if decision not in ("grantForTurn", "grantForTurnWithStrictAutoReview", "grantForSession"):
            return denied
        return {
            "permissions": grant, "scope": "session" if decision == "grantForSession" else "turn",
            "strictAutoReview": decision == "grantForTurnWithStrictAutoReview",
        }

    async def _mcp_form(self, params: Payload) -> Payload:
        """只为当前内核轮次展示普通 MCP 表单，拒绝身份不明和迟到的输入。"""
        declined: Payload = {"action": "decline", "content": None, "_meta": None}
        active = self.active_turn
        schema = params.get("requestedSchema")
        if (
            active is None
            or active != (params.get("threadId"), params.get("turnId"))
            or params.get("mode") != "form" or not isinstance(schema, dict)
            or params.get("task") is not None
        ):
            return declined
        try:
            if len(json.dumps(params, ensure_ascii=False).encode("utf-8")) > 65536:
                return declined
            server = elicitation_text(params.get("serverName"), limit=256)
            if not server.strip() or not server.isprintable():
                return declined
            environment = params.get("environmentId")
            if environment is not None:
                label = elicitation_text(environment, limit=256)
                if not label.strip() or not label.isprintable():
                    return declined
                server = f"{server} ({label})"
            ctx = self.context
            identity = f"mcp-input-{uuid.uuid4().hex}"
            meta = params.get("_meta")
            if meta:
                if not isinstance(meta, dict) or meta.get("agent_runtime_approval_kind") != "mcp_tool_call":
                    return declined
                tool = meta.get("tool_name")
                arguments = meta.get("tool_params", {})
                coordinator = ctx.approval_coordinator
                if (
                    coordinator is None or ctx.permissions.approval_policy == "never"
                    or not isinstance(tool, str) or not tool.strip() or not tool.isprintable()
                    or not isinstance(arguments, dict)
                ):
                    return declined
                outcome = await coordinator.request_outcome({
                    "id": identity, "request_id": identity, "call_id": identity, "turn_id": ctx.turn_id,
                    "kind": "mcp_tool_call", "server": server, "tool_name": tool,
                    "tool": f"mcp__{server}__{tool}", "arguments": arguments,
                    "available_decisions": ["accept", "cancel"], "risk": "local_policy",
                })
                if self.active_turn is not active or outcome.decision != "accept":
                    return declined
                return {"action": "accept", "content": {}, "_meta": None}
            if self.elicitation is None:
                return declined
            request = elicitation_form(
                schema, message=params.get("message"),
                request_id=identity, server=server,
                invocation=McpInvocation(ctx.sid, ctx.turn_id, identity, ctx.agent.agent_id),
            )
            response = await self.elicitation.request_elicitation(request)
            if self.active_turn is not active:
                return {"action": "cancel", "content": None, "_meta": None}
            request.validate_response(response)
        except ValueError:
            return declined
        if response.action != "accept":
            return {**declined, "action": response.action}
        content: Payload = {}
        for key, value in response.content:
            content[key] = list(value) if isinstance(value, tuple) else value
        return {"action": "accept", "content": content, "_meta": None}

    async def _ask(self, params: Payload) -> Payload:
        """将内核问题投递到宿主交互队列，取消或非交互执行时不代答。"""
        questions = params.get("questions")
        if self.elicitation is None or not isinstance(questions, list) or not questions:
            return {"answers": {}}
        fields: list[ElicitationField] = []
        for question in questions:
            if not isinstance(question, dict) or question.get("isSecret"):
                return {"answers": {}}
            name, prompt = question.get("id"), question.get("question")
            if not isinstance(name, str) or not name or not isinstance(prompt, str):
                return {"answers": {}}
            options = question.get("options")
            labels = [
                str(option["label"]) for option in options
                if isinstance(option, dict) and option.get("label")
            ] if isinstance(options, list) else []
            fields.append(ElicitationField(
                name, prompt, str(question.get("header") or ""), "string", True,
                choices=tuple((label, label) for label in labels) if not question.get("isOther") else (),
            ))
        ctx = self.context
        item = str(params.get("itemId") or params.get("turnId") or ctx.turn_id)
        response = await self.elicitation.request_elicitation(ElicitationRequest(
            f"{ctx.turn_id}-{item}", "local", McpInvocation(ctx.sid, ctx.turn_id, item, ctx.agent.agent_id),
            "请补充任务信息", tuple(fields),
        ))
        if response.action != "accept":
            return {"answers": {}}
        return {"answers": {key: {"answers": [str(value)]} for key, value in response.content}}

    async def _call(self, params: Payload) -> Payload:
        """按本轮清单和现有审批策略执行一次动态工具调用。"""
        function, args, call = params.get("tool"), params.get("arguments"), params.get("callId")
        denied: Payload = {"success": False, "contentItems": [{"type": "inputText", "text": "Tool call denied"}]}
        if self.runner is None or not isinstance(function, str):
            return denied
        name = self._names.get(function)
        if name is None or not isinstance(args, dict) or not isinstance(call, str) or not call.strip():
            return denied
        invocation = ToolInvocation(
            turn=self.context, call_id=call, name=name, arguments=args,
            meta=meta_for_tool(self.runner.tools, name),
        )
        outcome = await self.runner.execute(invocation, use_coding_trace=True, display=False)
        result_text = "\n".join((outcome.result.text, *outcome.additional_context))
        content: list[ThawedJsonValue] = [{"type": "inputText", "text": result_text}]
        attachments = outcome.result.fields.get("attachments")
        if isinstance(attachments, list):
            for attachment in attachments:
                url = attachment.get("data_url") if isinstance(attachment, dict) else None
                if isinstance(url, str) and url.lower().startswith("data:image/") and ";base64," in url:
                    content.append({"type": "inputImage", "imageUrl": url})
        return {"success": outcome.result.ok, "contentItems": content}


if __name__ == '__main__':
    pass
