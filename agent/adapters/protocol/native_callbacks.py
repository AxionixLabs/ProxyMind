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
from pathlib import (
    Path,
    PurePosixPath,
)

from agent.adapters.protocol.native_config import HOST_CALLBACK_TIMEOUT_SEC
from agent.adapters.protocol.native_sky import SkyAuthorization
from agent.application.mcp.elicitation import (
    elicitation_form,
    elicitation_text,
)
from agent.application.tools.catalog import meta_for_tool
from agent.application.turns.context import (
    ToolInvocation,
    TurnContext,
)
from agent.domain.identifiers import derive_stable_id
from agent.domain.mcp_elicitation import (
    ELICITATION_TEXT_LIMIT,
    ElicitationField,
    ElicitationRequest,
    McpInvocation,
)
from agent.domain.tool_policy import (
    RESERVED_HOST_TOOLS,
)
from agent.harness.tools.client_calls import ClientToolCallRunner
from agent.ports.mcp_elicitation import McpElicitationHandler
from agent.protocol.json_value import ThawedJsonValue
from observability import observe
from protocol.schema.turn_inputs import MAX_USER_INPUT_TEXT_CHARS

if typing.TYPE_CHECKING:
    from protocol.eidos.requests import ServerReply
    from protocol.schema.eidos import FileChangeThreadItem

Payload = dict[str, ThawedJsonValue]


def _exposure(name: str, tool: Payload) -> bool:
    """在本轮过滤后的目录上确定调用入口，服务不能覆盖本地保留名。"""
    meta = tool.get("meta")
    if (
        not name or name in RESERVED_HOST_TOOLS or name != name.strip() or name.startswith("mcp__")
        or not isinstance(tool.get("inputSchema"), dict) or not isinstance(meta, dict)
        or meta.get("hidden") or meta.get("external")
    ):
        return False
    return meta.get("service") is True and not meta.get("client_builtin")


def _function_name(name: str) -> str:
    """避开内核 MCP 保留名，并满足兼容模型的函数名字符及长度限制。"""
    value = name
    if value != "mcp" and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", value):
        return value
    prefix = re.sub(r"[^a-zA-Z0-9_-]", "_", value)[:47]
    return f"{prefix}_{hashlib.sha256(name.encode('utf-8')).hexdigest()[:16]}"


def host_tools(tools: typing.Iterable[Payload]) -> dict[str, Payload]:
    """只导出业务服务的动态工具。"""
    result: dict[str, Payload] = {}
    for tool in tools:
        name = tool.get("name")
        if not isinstance(name, str):
            continue
        if not _exposure(name, tool):
            continue
        if name in result:
            raise ValueError(f"重复的宿主工具 {name}")
        result[name] = {
            "type": "function", "name": _function_name(name),
            "description": str(tool.get("description") or name), "inputSchema": tool["inputSchema"],
        }
    return result


def host_catalog(tools: list[Payload], exported: dict[str, Payload]) -> list[Payload]:
    """只保留核验过的宿主工具。"""
    allowed: list[Payload] = []
    for tool in tools:
        name = tool.get("name")
        if not isinstance(name, str) or name not in exported:
            continue
        if _exposure(name, tool):
            allowed.append(tool)
    return allowed


def _permission_profiles(raw: ThawedJsonValue, *, cloud: bool) -> tuple[Payload, Payload] | None:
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
            if not isinstance(path, str) or not path.isprintable() or path != path.strip():
                return None
            # 云端工作区位于 Linux 容器，与客户端操作系统无关。
            if not (PurePosixPath(path) if cloud else Path(path)).is_absolute():
                return None
            visible.append({"access": access, "path": path})
            validated.append({"access": access, "path": {"type": "path", "path": path}})
        if visible:
            display["file_system"] = {"entries": visible}
            grant["fileSystem"] = {"entries": validated}
    return (display, grant) if grant else None


def _approval_identity(
    context: TurnContext, method: str, item: str, params: Payload,
) -> Payload | None:
    """同一操作的初次审批、沙箱重试和输入审批各有独立身份。"""
    callback = params.get("approvalId")
    if callback is not None and (
        not isinstance(callback, str) or not callback.strip() or callback != callback.strip()
    ):
        return None
    key = derive_stable_id("approval", json.dumps([
        context.sid, context.turn_id, method, params.get("threadId"), params.get("turnId"), item, callback,
    ]))
    return {
        "id": key, "request_id": key, "action_id": key,
        "call_id": item, "approval_id": callback or item,
        "sid": context.sid, "turn_id": context.turn_id, "kernel_approval": True,
    }


def _command_details(params: Payload, *, cloud: bool) -> Payload | None:
    """区分命令、终端输入和网络请求，不能完整展示的权限不得授权。"""
    kind, command = params.get("kind", "command"), params.get("command")
    if kind not in ("command", "humanCommand", "writeStdin"):
        return None
    network = params.get("networkApprovalContext")
    details: Payload = {"kind": "command", "tool": "exec_command"}
    if network is not None:
        if not isinstance(network, dict) or kind == "writeStdin":
            return None
        host, protocol = network.get("host"), network.get("protocol")
        if (
            not isinstance(host, str) or not host or not host.isprintable() or host != host.strip()
            or not isinstance(protocol, str) or protocol not in ("http", "https", "socks5Tcp", "socks5Udp")
        ):
            return None
        protocol = {"socks5Tcp": "socks5_tcp", "socks5Udp": "socks5_udp"}.get(protocol, protocol)
        details.update(kind="network_access", host=host, protocol=protocol, target=f"{protocol}://{host}")
    elif not isinstance(command, str) or not command.strip():
        return None
    elif kind == "writeStdin":
        details.update(kind="write_stdin", tool="write_stdin", input=command)
    if params.get("additionalPermissions") is not None:
        profiles = _permission_profiles(params["additionalPermissions"], cloud=cloud)
        if profiles is None:
            return None
        details["additional_permissions"] = profiles[0]
    return details


_EXEC_RULE = "acceptWithExecpolicyAmendment"
_NETWORK_RULE = "applyNetworkPolicyAmendment"


def _default_decisions(approval: Payload, params: Payload) -> list[ThawedJsonValue]:
    """仅在内核未指定选项时按请求类型生成默认项。"""
    choices: list[ThawedJsonValue] = ["accept"]
    if approval["kind"] == "apply_patch":
        return ["accept", "acceptForSession", "decline", "cancel"]
    if approval["kind"] == "network_access":
        choices.append("acceptForSession")
        proposals = params.get("proposedNetworkPolicyAmendments")
        if isinstance(proposals, list):
            for rule in proposals:
                if isinstance(rule, dict) and rule.get("action") == "allow":
                    choices.append({_NETWORK_RULE: {"network_policy_amendment": rule}})
                    break
    elif "additional_permissions" not in approval and params.get("proposedExecpolicyAmendment"):
        choices.append({_EXEC_RULE: {"execpolicy_amendment": params["proposedExecpolicyAmendment"]}})
    choices.append("cancel")
    return choices


def _approval_decisions(approval: Payload, params: Payload) -> Payload:
    """保留内核选项顺序和原始回包，只展示能准确表达范围的策略提案。"""
    raw = params.get("availableDecisions")
    if raw is None:
        raw = _default_decisions(approval, params)
    if not isinstance(raw, list):
        return {}
    choices: Payload = {}
    for option in raw:
        if isinstance(option, str) and option in ("accept", "acceptForSession", "decline", "cancel"):
            choices[option] = option
        elif isinstance(option, dict) and len(option) == 1:
            name, rule = next(iter(option.items()))
            if not isinstance(rule, dict) or len(rule) != 1:
                continue
            if name == _EXEC_RULE and approval["kind"] == "command":
                prefix = rule.get("execpolicy_amendment")
                if not isinstance(prefix, list) or not prefix or not all(
                    isinstance(token, str) and token.strip() and token.isprintable() for token in prefix
                ):
                    continue
                approval["proposed_execpolicy_amendment"] = {"command": prefix}
            elif name == _NETWORK_RULE and approval["kind"] == "network_access":
                amendment = rule.get("network_policy_amendment")
                if amendment == {"host": approval["host"], "action": "allow"}:
                    approval["proposed_network_policy_amendment"] = amendment
                elif amendment == {"host": approval["host"], "action": "deny"}:
                    name = "denyWithNetworkPolicyAmendment"
                    approval["proposed_network_deny_amendment"] = amendment
                else:
                    continue
            else:
                continue
            if name in choices and choices[name] != option:
                return {}
            choices[name] = option
    return choices


def _cancel_mcp_tool(reason: typing.Literal["user", "interrupted", "non_interactive"]) -> Payload:
    """标明工具审批取消来源，避免内核把无来源的取消解释成用户操作。"""
    return {
        "action": "cancel", "content": None,
        "_meta": {"agent_runtime_approval_cancellation_reason": reason},
    }


def _option_preview(text: str) -> str:
    """仅缩短超长的展示副本，保留首尾以区分具有相同前缀的选项。"""
    if len(text) <= ELICITATION_TEXT_LIMIT:
        return text
    half = ELICITATION_TEXT_LIMIT // 2
    return text[:half] + "…" + text[-(half - 1):]


def _question_field(question: ThawedJsonValue) -> ElicitationField:
    """保留提问选项和描述，额外允许自填不会取消原有选项。"""
    if not isinstance(question, dict) or question.get("isSecret", False) is not False:
        raise ValueError("不支持的提问")
    name = elicitation_text(question.get("id"), limit=256)
    prompt = elicitation_text(question.get("question"))
    header = elicitation_text(question.get("header", ""))
    other = question.get("isOther", False)
    if not name.strip() or not prompt.strip() or not isinstance(other, bool):
        raise ValueError("无效的提问")
    descriptions: dict[str, str] = {}
    options = question.get("options")
    if options is not None:
        if not isinstance(options, list):
            raise ValueError("无效的提问选项")
        for option in options:
            if not isinstance(option, dict):
                raise ValueError("无效的提问选项")
            # 原始选项采用宿主单次文本预算。先检查全部字符，不能让省略部分绕过安全校验。
            label = elicitation_text(option.get("label"), limit=MAX_USER_INPUT_TEXT_CHARS)
            if not label.strip() or label in descriptions:
                raise ValueError("选项名称为空或重复")
            description = elicitation_text(option.get("description", ""), limit=MAX_USER_INPUT_TEXT_CHARS)
            descriptions[label] = _option_preview(description)
    return ElicitationField(
        name, prompt, header, "string", False, min_length=1,
        choices=tuple((label, _option_preview(label)) for label in descriptions),
        choice_descriptions=tuple(descriptions.items()), allow_other=other,
    )


@dataclass(slots=True)
class HostCallbacks:
    """绑定单轮工具快照和交互端口，拒绝未声明的请求。"""

    context: TurnContext
    tools: dict[str, Payload]
    preferences: Payload
    elicitation: McpElicitationHandler | None
    runner: ClientToolCallRunner | None = None
    cloud_host: str = ""
    active_turn: tuple[str, str] | None = field(default=None, init=False)
    source: dict[str, str] = field(default_factory=dict, init=False)
    _names: dict[str, str] = field(default_factory=dict, init=False)
    _changes: dict[tuple[str, str, str], FileChangeThreadItem] = field(default_factory=dict, init=False)
    _changed: asyncio.Condition = field(default_factory=asyncio.Condition, init=False)
    _sky: SkyAuthorization | None = field(default=None, init=False)

    def bind_sky(self, server: Payload) -> None:
        """仅在本地内置运行库经核验并通过重名检查后启用宿主授权。"""
        env = server.get("env", {})
        if not isinstance(env, dict):
            raise ValueError("Invalid Sky environment")
        surfaces = env.get("SKY_SURFACES", "")
        if not isinstance(surfaces, str):
            raise ValueError("Invalid Sky surfaces")
        enabled = surfaces.split(",")
        server["env"] = {**env, "SKY_AUTHORIZATION": "host-v1"}
        self._sky = SkyAuthorization("computer" in enabled, "browser" in enabled)

    def __post_init__(self) -> None:
        """冻结本轮唯一映射，拒绝别名冲突和未实际登记的名称。"""
        for name, spec in self.tools.items():
            function = spec.get("name")
            if (not isinstance(function, str) or not function or function in self._names
                    or name in RESERVED_HOST_TOOLS or function in RESERVED_HOST_TOOLS):
                raise ValueError(f"宿主工具函数名无效或冲突 {name}")
            self._names[function] = name

    def display_name(self, function: str) -> str:
        """仅将当前轮次已发布的动态函数还原为宿主工具名。"""
        return self._names.get(function, function)

    def _approval_environment(self, params: Payload) -> tuple[str, str, str]:
        """分隔宿主和云端授权，保留云端内核区分的工作区身份。"""
        environment = str(params.get("environmentId") or "")
        reason = str(params.get("reason") or "")
        if self.cloud_host:
            location = f"Cloud ({self.cloud_host})"
            return (
                f"{location} · {environment}" if environment else location,
                f"{location} · {reason}" if reason else location,
                str(params.get("cwd") or location),
            )
        return environment, reason, str(params.get("cwd") or self.context.cwd)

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

    async def answer(self, method: str, params: Payload) -> Payload | ServerReply:
        """在协议客户端截止前撤下未完成的交互，超时按各自正式契约收束。"""
        deadline = asyncio.timeout(HOST_CALLBACK_TIMEOUT_SEC)
        try:
            async with deadline:
                response = await self._dispatch(method, params)
            if not deadline.expired():
                return response
        except TimeoutError:
            if not deadline.expired():
                raise
        observe("kernel.callback.timeout", level="WARNING", method=method)
        if method == "item/tool/call":
            return {"success": False, "contentItems": [{
                "type": "inputText", "text": "Host tool timed out. Verify the outcome before retrying.",
            }]}
        if method == "item/tool/requestUserInput":
            return {"answers": {}}
        if method == "mcpServer/elicitation/request":
            meta = params.get("_meta")
            if isinstance(meta, dict) and meta.get("agent_runtime_approval_kind") == "mcp_tool_call":
                return _cancel_mcp_tool("interrupted")
            return {"action": "cancel", "content": None, "_meta": None}
        if method == "item/permissions/requestApproval":
            return {"permissions": {}, "scope": "turn"}
        return {"decision": "cancel"}

    async def _dispatch(self, method: str, params: Payload) -> Payload | ServerReply:
        """在当前事件循环等待工具、用户输入和最小范围的一次性审批。"""
        if method == "item/tool/call":
            return await self._call(params)
        if method == "item/tool/requestUserInput":
            return await self.ask(params)
        if method == "mcpServer/elicitation/request":
            return await self._mcp_form(params)
        if method == "item/permissions/requestApproval":
            return await self._permissions(params)
        coordinator = self.context.approval_coordinator
        item = params.get("itemId")
        if (
            coordinator is None or self.context.permissions.approval_policy == "never"
            or not isinstance(item, str) or not item.strip()
            or method not in {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}
        ):
            return {"decision": "decline"}
        patch = method == "item/fileChange/requestApproval"
        identity = _approval_identity(self.context, method, item, params)
        if identity is None:
            return {"decision": "decline"}
        environment, reason, cwd = self._approval_environment(params)
        approval: Payload = {
            **identity, **self.source,
            "arguments": dict(params), "category": "patch" if patch else "exec",
            "command": str(params.get("command") or ""),
            "reason": reason or "This action requires additional permissions.", "cwd": cwd,
            "risk": "local_policy", "environment_id": environment or "host",
        }
        if patch:
            approval.update(kind="apply_patch", tool="apply_patch")
            root = params.get("grantRoot")
            if root is not None:
                if not isinstance(root, str) or not root.strip() or not root.isprintable():
                    return {"decision": "decline"}
                approval["reason"] = f"{approval['reason']}\nWrite access for this session: {root}"
            details = await self._patch_details(params, item)
        else:
            details = _command_details(params, cloud=bool(self.cloud_host))
        if details is None:
            return {"decision": "decline"}
        approval.update(details)
        choices = _approval_decisions(approval, params)
        if not choices:
            return {"decision": "decline"}
        approval["available_decisions"] = list(choices)
        outcome = await coordinator.request_outcome(approval)
        refusal = "cancel" if "cancel" in choices and "decline" not in choices else "decline"
        return {"decision": choices.get(outcome.decision, refusal)}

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
        profiles = _permission_profiles(params.get("permissions"), cloud=bool(self.cloud_host))
        if profiles is None:
            return denied
        display, grant = profiles
        identity = _approval_identity(self.context, "item/permissions/requestApproval", item, params)
        if identity is None:
            return denied
        environment, reason, cwd = self._approval_environment(params)
        outcome = await coordinator.request_outcome({
            **identity, **self.source,
            "kind": "request_permissions", "tool": "request_permissions",
            "arguments": {"permissions": display, "reason": reason, "environment_id": environment},
            "permissions": display, "reason": reason, "environment_id": environment,
            "cwd": cwd,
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
            if self.cloud_host:
                server = f"Cloud ({self.cloud_host}) · {server}"
            ctx = self.context
            identity = f"mcp-input-{uuid.uuid4().hex}"
            meta = params.get("_meta")
            if isinstance(meta, dict) and "sky/authorization" in meta:
                info = meta["sky/authorization"]
                if (self._sky is None or server != "cua_repl" or environment is not None
                        or not isinstance(info, dict) or len(meta) != 1):
                    return declined
                invocation = McpInvocation(ctx.sid, ctx.turn_id, identity, ctx.agent.agent_id)
                if (schema.get("type") != "object" or schema.get("required") != ["allow"]
                        or schema.get("properties") != {"allow": {"type": "boolean"}}):
                    return declined
                decision = await self._sky.decide(
                    active, lambda: self.active_turn is active, info,
                    elicitation_text(params.get("message"), limit=65536), invocation, ctx.permissions, self.elicitation,
                )
                return {"action": decision, "content": {"allow": True} if decision == "accept" else None, "_meta": None}
            if meta:
                if not isinstance(meta, dict) or meta.get("agent_runtime_approval_kind") != "mcp_tool_call":
                    return declined
                tool = meta.get("tool_name")
                arguments = meta.get("tool_params", {})
                coordinator = ctx.approval_coordinator
                if not isinstance(tool, str) or not tool.strip() or not tool.isprintable() or not isinstance(arguments, dict):
                    return declined
                if coordinator is None or ctx.permissions.approval_policy == "never":
                    return _cancel_mcp_tool("non_interactive") if self.elicitation is None else declined
                persist = meta.get("persist")
                modes = persist if isinstance(persist, list) else [persist]
                remember = {
                    decision: scope
                    for decision, scope in (("acceptForSession", "session"), ("acceptAndRemember", "always"))
                    if scope in modes
                }
                outcome = await coordinator.request_outcome({
                    "id": identity, "request_id": identity, "call_id": identity, "turn_id": ctx.turn_id,
                    **self.source, "sid": ctx.sid, "kernel_approval": True,
                    "kind": "mcp_tool_call", "server": server, "tool_name": tool,
                    "tool": f"mcp__{server}__{tool}", "arguments": arguments,
                    "available_decisions": ["accept", *remember, "decline", "cancel"], "risk": "local_policy",
                })
                if self.active_turn is not active:
                    return declined
                if outcome.source != "user" or outcome.reason != "user":
                    if outcome.reason == "policy" and self.elicitation is None:
                        return _cancel_mcp_tool("non_interactive")
                    return _cancel_mcp_tool("interrupted")
                if outcome.decision in remember:
                    return {"action": "accept", "content": {}, "_meta": {"persist": remember[outcome.decision]}}
                if outcome.decision == "accept":
                    return {"action": "accept", "content": {}, "_meta": None}
                if outcome.decision == "cancel":
                    return _cancel_mcp_tool("user")
                return declined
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

    async def ask(self, params: Payload) -> Payload | ServerReply:
        """将内核问题投递到宿主交互队列，取消或非交互执行时不代答。"""
        questions = params.get("questions")
        item = params.get("itemId")
        is_blocking = params.get("isBlocking", True)
        if (
            self.elicitation is None or not isinstance(questions, list) or not questions
            or not isinstance(item, str) or not item.strip() or not isinstance(is_blocking, bool)
        ):
            return {"answers": {}}
        ctx = self.context
        try:
            fields = tuple(_question_field(question) for question in questions)
            if len({field.name for field in fields}) != len(fields):
                return {"answers": {}}
            request = ElicitationRequest(
                f"{ctx.turn_id}-{item}", self.cloud_host or "local", McpInvocation(ctx.sid, ctx.turn_id, item, ctx.agent.agent_id),
                "Provide more information about this task.", fields, origin="user_input", is_blocking=is_blocking,
            )
            response = await self.elicitation.request_elicitation(request)
            request.validate_response(response)
        except ValueError:
            return {"answers": {}}
        answers: Payload = {}
        if response.action == "accept":
            for question in fields:
                option, note = response.question_answer(question)
                items: list[ThawedJsonValue] = [option] if option is not None else []
                if note:
                    items.append(f"user_note: {note}")
                answers[question.name] = {"answers": items}
        result: Payload = {"answers": answers}
        if response.on_sent is None:
            return result
        from protocol.eidos.requests import ServerReply

        return ServerReply(result, response.on_sent)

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
        outcome = await self.runner.execute(invocation)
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
