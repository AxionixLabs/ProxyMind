# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""宿主只在当前本地轮次内记住用户明确授予的脚本和设备范围。"""

import asyncio
import base64
import ipaddress
import json
import re
import sys
import typing
from dataclasses import (
    dataclass,
    field,
    replace,
)
from urllib.parse import urlsplit

from agent.adapters.protocol.sky_wire import (
    DESKTOP_ACTIONS,
    MAX_DEVICE_STEPS,
    PRIMARY_READ,
    SYSTEM_ACTIONS,
    WINDOW_ACTIONS,
    computer_confirmation,
    computer_operation,
)
from agent.application.mcp.elicitation import elicitation_text
from agent.domain.mcp_elicitation import (
    ElicitationField,
    ElicitationRequest,
    ElicitationResponse,
    McpInvocation,
)
from agent.domain.policies import PermissionSettings
from agent.ports.mcp_elicitation import McpElicitationHandler
from agent.protocol.json_value import ThawedJsonValue

Payload = dict[str, ThawedJsonValue]
Verdict = typing.Literal["accept", "cancel", "decline", "review"]
_APPROVAL_TIMEOUT = 90
_SITE = frozenset({"origin", "browser_input", "upload", "download", "page_script"})
_ENVELOPE = frozenset({"version", "threadId", "turnId", "callId", "session", "step", "action"})
_READ_ONLY_DENIED = WINDOW_ACTIONS - {"observe", "screenshot"} | {
    "request_input", "launch_app", "browser_input", "upload", "download", "page_script",
}


def _identifier(value: ThawedJsonValue) -> str:
    """只接受有界、非空的调用或目标标识。"""
    if not isinstance(value, str) or not value.strip() or len(value) > 512 or not value.isprintable():
        raise ValueError("Invalid Sky identity")
    return value


def _origin(value: ThawedJsonValue) -> str:
    """只接受由协议、规范主机名和非默认端口组成的网页来源。"""
    origin = _identifier(value)
    url = urlsplit(origin)
    host = url.hostname
    if url.scheme not in {"http", "https"} or not host:
        raise ValueError("Invalid Sky origin")
    if ":" in host:
        host = f"[{ipaddress.IPv6Address(host).compressed}]"
        if "%" in host:
            raise ValueError("Invalid Sky host")
    elif re.fullmatch(r"[0-9]+|0x[a-f0-9]*", host.removesuffix(".").rsplit(".", 1)[-1]):
        host = str(ipaddress.IPv4Address(host))
    elif not re.fullmatch(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*\.?", host):
        raise ValueError("Invalid Sky host")
    port = url.port
    suffix = "" if port in (None, 443 if url.scheme == "https" else 80) else f":{port}"
    if origin != f"{url.scheme}://{host}{suffix}":
        raise ValueError("Expected a canonical Sky origin")
    return origin


def _requires_confirmation(action: str, info: Payload) -> bool:
    """无法从原生控件判断用途的输入和可能提交或外发的操作不沿用窗口授权。"""
    if action in SYSTEM_ACTIONS or action in {"browser_input", "page_script", "upload", "download", "request_input", "launch_app"}:
        return True
    return action in WINDOW_ACTIONS and action != "activate" and computer_confirmation(action, info)


@dataclass(frozen=True, slots=True)
class _Operation:
    """已验证的单步操作，窗口身份仅对所属的运行中应用有效。"""

    action: str
    app: str = ""
    target: str = ""
    origin: str = ""
    sensitive: bool = False
    primary: bool = False
    combined: bool = False

    @classmethod
    def parse(cls, info: Payload, computer: bool, browser: bool) -> "_Operation":
        """校验每种动作允许的字段，禁止将缺失的应用或站点身份降级为通用授权。"""
        action = _identifier(info.get("action"))
        details = info.keys() - _ENVELOPE
        app = target = origin = ""
        if computer and action in WINDOW_ACTIONS:
            app = _identifier(info.get("appId"))
            target = _identifier(info.get("target"))
            details -= {"appId", "target"}
            if action in {"invoke", "set_value"}:
                if "control" in info:
                    _identifier(info["control"])
                details.discard("control")
            if action == "press_key":
                details.discard("keys")
        elif computer and action in DESKTOP_ACTIONS:
            if action == "launch_app":
                app = _identifier(info.get("appId"))
                details.discard("appId")
        elif browser and action in _SITE:
            origin = _origin(info.get("origin"))
            details.discard("origin")
        elif not (browser and action == "browser"):
            raise ValueError("Unsupported Sky capability")
        if details:
            raise ValueError("Invalid Sky operation fields")
        return cls(action, app, target, origin, _requires_confirmation(action, info))


@dataclass(slots=True)
class SkyAuthorization:
    """每个已验证的内置连接使用独立的临时授权，不写入会话、回执或通用工具策略。"""

    computer: bool
    browser: bool
    primary: bool = False
    _surfaces: set[str] = field(default_factory=set)
    _turn: tuple[str, str] | None = None
    _session: str = ""
    _retired: set[str] = field(default_factory=set)
    _calls: set[str] = field(default_factory=set)
    _call: str = ""
    _step: int = 0
    _resetting: bool = False
    _screenshot: bool = False
    _operations: int = 0
    _turn_steps: int = 0
    _pending: bool = False
    _review: tuple[str, str, float] | None = None
    _dialog: asyncio.Task[ElicitationResponse] | None = None
    _blocked: bool = False
    _scripts: bool = False
    _window_scope: typing.Literal["", "list", "computer"] = ""
    _access: dict[tuple[str, str], str] = field(default_factory=dict)
    _origins: set[str] = field(default_factory=set)

    def _reset_desktop(self) -> None:
        """撤销窗口和列举权限，不影响当前脚本的执行状态。"""
        self._window_scope = ""
        self._access.clear()

    def _clear(self) -> None:
        """释放当前进程代次的全部授权。"""
        self._review = None
        self._scripts = False
        self._surfaces.clear()
        self._origins.clear()
        self._reset_desktop()

    def revoke(self, active: tuple[str, str]) -> None:
        """拒绝本轮后续操作以及已撤销请求的迟到回执。"""
        self._turn = active
        self._blocked = True
        self._clear()
        if self._dialog is not None:
            self._dialog.cancel()

    def _lifecycle(self, info: Payload, phase: str) -> _Operation:
        """核验脚本、重置和结果的目标与字段，禁止借回执扩大执行范围。"""
        surface = "computer" if self.computer else "browser" if self.browser else "isolated"
        fields = info.keys() - _ENVELOPE - {"surface"}
        if info.get("surface") != surface:
            raise ValueError("Unexpected Sky surface")
        if self.primary:
            if not self.computer or info.get("scope") != "desktop":
                raise ValueError("Missing primary display scope")
            fields.discard("scope")
        if phase == "result":
            text = info.get("text")
            if "jpeg" in info:
                jpeg = info["jpeg"]
                if (not self.primary or not self._screenshot or not isinstance(jpeg, str)
                        or not 0 < len(jpeg) <= 1398104 or len(base64.b64decode(jpeg, validate=True)) > 1 << 20):
                    raise ValueError("Invalid Sky image")
                fields.discard("jpeg")
            elif self._screenshot and info.get("ok") is True:
                raise ValueError("Missing Sky image")
            if (fields != {"ok", "text"} or type(info.get("ok")) is not bool
                    or not isinstance(text, str) or len(text.encode("utf-8")) > 65536):
                raise ValueError("Invalid Sky result")
        else:
            code, timeout = info.get("code"), info.get("timeoutMs")
            if (fields != {"code", "timeoutMs"} or not isinstance(code, str) or (code == "") != (phase == "reset")
                    or len(code.encode("utf-8")) > 8192 or type(timeout) is not int or not 1 <= timeout <= 90000):
                raise ValueError("Invalid Sky script")
        return _Operation(phase, primary=self.primary)

    def _admit(self, active: tuple[str, str], info: Payload) -> _Operation:
        """核对内外层身份、工作进程代次和单个脚本内的严格操作顺序。"""
        if (not _ENVELOPE.issubset(info)
                or type(info.get("version")) is not int or info.get("version") != 1
                or (info.get("threadId"), info.get("turnId")) != active):
            raise ValueError("Invalid Sky authorization envelope")
        call, session = _identifier(info.get("callId")), _identifier(info.get("session"))
        if len(call.encode("utf-8")) > 128 or len(session.encode("utf-8")) > 128:
            raise ValueError("Oversized Sky call identifier")
        phase = _identifier(info.get("action"))
        device = phase == "operation"
        if phase in ("script", "reset", "result"):
            operation = self._lifecycle(info, phase)
        elif "scope" in info:
            if not self.primary or not self.computer or info["scope"] != "desktop" or info.get("surface") != "computer":
                raise ValueError("Unbound primary display")
            extra = info.keys() - _ENVELOPE - {"scope", "surface"}
            if not device or extra not in ({"proposal"}, {"proposal", "control"}) or self._operations >= MAX_DEVICE_STEPS:
                raise ValueError("Invalid primary operation")
            params = computer_operation(info.get("proposal"), call, self._operations, primary=True)
            kind = _identifier(params["action"])
            if kind == "screenshot":
                if self._screenshot:
                    raise ValueError("Repeated Sky capture")
                self._screenshot = True
            if "control" in info:
                params["control"] = _identifier(info["control"])
            operation = _Operation(kind, sensitive=computer_confirmation(kind, params), primary=True)
        elif device:
            if (self.primary or not self.computer or info.get("surface") != "computer"
                    or info.keys() - _ENVELOPE - {"surface", "proposal", "appId", "target", "control"}):
                raise ValueError("Unbound Sky operation")
            params = computer_operation(info.get("proposal"), call, self._operations)
            facts = {k: v for k, v in info.items() if k in ("appId", "target", "control")}
            operation = _Operation.parse({**facts, **params}, True, False)
        else:
            operation = _Operation.parse(info, False, self.browser)
        step = info.get("step")
        if type(step) is not int:
            raise ValueError("Missing Sky step")
        if self._turn != active:
            self._clear()
            self._turn, self._session = active, ""
            self._turn_steps = 0
            self._calls.clear()
            self._retired.clear()
            self._blocked = False
        if self._blocked or session in self._retired:
            raise ValueError("Revoked Sky session")
        if phase in ("script", "reset"):
            if self.primary != operation.primary or step != 0 or call in self._calls:
                raise ValueError("Repeated Sky script")
            if self._session != session:
                self._retired.add(self._session)
                self._session = session
                self._clear()
            self._calls.add(call)
            self._call, self._step = call, 0
            self._operations = 0
            self._resetting = phase == "reset"
            self._screenshot = False
        elif session != self._session or call != self._call or step != self._step + 1:
            raise ValueError("Stale Sky step")
        elif phase == "result":
            self._call = ""
        elif self._resetting:
            raise ValueError("Unexpected operation during reset")
        self._step = step
        if device:
            if self._turn_steps >= MAX_DEVICE_STEPS:
                raise ValueError("Sky turn device budget exhausted")
            self._turn_steps += 1
            self._operations += 1
        if self.primary and phase not in ("script", "reset", "result"):
            surface = "computer" if device else "browser"
            if self._surfaces and surface not in self._surfaces:
                operation = replace(operation, sensitive=True, combined=True)
            self._surfaces.add(surface)
        return operation

    async def decide(
        self, active: tuple[str, str], current: typing.Callable[[], bool], info: Payload, message: str,
        invocation: McpInvocation, permissions: PermissionSettings, dialog: McpElicitationHandler | None,
        review: str | None = None,
    ) -> Verdict:
        """只有当前轮次仍有效且收到明确同意时才扩大授权，拒绝和超时终止后续请求。"""
        if not current():
            return "cancel"
        if self._pending:
            self.revoke(active)
            return "cancel"
        self._pending = True
        result: Verdict = "decline"
        try:
            now = asyncio.get_running_loop().time()
            if review is not None or self._review is not None and active == self._turn:
                pending, self._review = self._review, None
                if (review == "approved" and pending is not None and self._turn == active and not self._blocked
                        and permissions.preset == "auto" and permissions.approvals_reviewer == "auto_review"
                        and pending[0] == json.dumps(info, sort_keys=True) and pending[1] == message and now < pending[2]):
                    result = "accept"
                return result
            operation = self._admit(active, info)
            if operation.action == "result":
                result = "accept"
            elif info["action"] == "reset":
                self._clear()
                result = "accept"
            elif operation.action == "reset":
                self._reset_desktop()
                result = "accept"
            else:
                if operation.action == "script" and info["code"] != message:
                    raise ValueError("Sky script does not match the approval message")
                result = await self._authorize(
                    operation, message, invocation, permissions, dialog, current,
                )
                if result == "review":
                    self._review = json.dumps(info, sort_keys=True), message, now + _APPROVAL_TIMEOUT
            return result
        finally:
            self._pending = False
            if result not in ("accept", "review"):
                self.revoke(active)

    def _covered(self, operation: _Operation) -> bool:
        """按运行实例和窗口分别匹配权限，站点授权不覆盖文件传输和页面脚本。"""
        action = operation.action
        if operation.target and self._window_scope == "computer":
            self._window_scope = "list"
            self._access[operation.app, operation.target] = "control"
        if operation.sensitive:
            return False
        if action == "script":
            return self._scripts
        if action in {"list_windows", "find_app"}:
            return bool(self._window_scope)
        if action == "origin":
            return operation.origin in self._origins
        if operation.target:
            for target in (operation.target, ""):
                grant = self._access.get((operation.app, target))
                if grant == "control" or grant == "capture" and action in {"observe", "screenshot"}:
                    return True
                if grant == "read" and action == "observe":
                    return True
        return False

    async def _authorize(
        self, operation: _Operation, message: str, invocation: McpInvocation,
        permissions: PermissionSettings, dialog: McpElicitationHandler | None, current: typing.Callable[[], bool],
    ) -> Verdict:
        """按实际动作匹配能力，敏感动作只接受单次确认，窗口授权不可转移。"""
        action = operation.action
        read_only = permissions.sandbox_mode == "read-only"
        if read_only and (action in _READ_ONLY_DENIED or
                          operation.primary and action != "script" and action not in PRIMARY_READ):
            return "decline"
        if (permissions.preset == "auto" and permissions.approvals_reviewer == "auto_review"
                and not operation.sensitive and not (operation.primary and action in PRIMARY_READ)):
            return "review"
        if operation.primary and not operation.sensitive:
            return "accept"
        if permissions.approval_policy == "never":
            return "accept" if permissions.preset == "full-access" and not operation.sensitive else "decline"
        if self._covered(operation):
            return "accept"
        if dialog is None:
            return "decline"
        choices = [("once", "Allow")]
        summaries: list[tuple[str, str]] = []
        notice = ""
        if operation.combined:
            message = "Allow this turn to share script variables between the browser and desktop?\n" + message
        if operation.origin:
            message = f"{action.replace('_', ' ').capitalize()} · {operation.origin}\n{message}"
        if operation.app:
            message = f"Application · {operation.app}\n{message}"
        if action == "script":
            choices.append(("scripts", "Allow scripts for this turn"))
            summaries.append(("scripts", "Scripts/turn"))
            notice = "Allow Sky to run this script?"
            message += "\nScripts run without direct network access."
            if self.browser:
                message += " Browser access is authorized separately."
            if self.computer and not self.primary:
                message += " Window listing includes app lookup, titles, positions, and process IDs."
                if sys.platform == "darwin":
                    message += " macOS may request Accessibility for all apps."
                choices.append(("list", "Allow scripts and window listing for this turn"))
                summaries.append(("list", "List + JS/turn"))
                if not read_only:
                    message += " Computer use includes listing windows, reading, capturing and controlling the first window used."
                    choices.append(("computer", "Allow scripts and computer use for this turn"))
                    summaries.append(("computer", "Control + JS/turn"))
        elif action in {"list_windows", "find_app"} and not operation.sensitive:
            choices.append(("list", "Allow app lookup and window listing for this turn"))
            summaries.append(("list", "Apps + windows/turn"))
        elif action == "origin" and not operation.sensitive:
            choices.append(("origin", "Allow reading this site for this turn"))
            message += "\nPage interactions, other sites, uploads, downloads and page scripts need separate approval."
        elif action == "browser_input":
            notice = "Allow this browser action once?"
        elif action == "permission_settings":
            choices[0] = ("once", "Open System Settings")
            message = "Open the macOS privacy settings? You decide whether to grant access.\n" + message
        elif action == "permission_recheck":
            choices[0] = ("once", "Recheck permissions")
            message = "Recheck macOS permissions after you finish changing the settings?\n" + message
        elif operation.target and not operation.sensitive:
            if action in {"observe", "screenshot"}:
                scope, label = ("capture", "reading and capturing") if action == "screenshot" else ("read", "reading")
                choices.append((scope, f"Allow {label} this window for this turn"))
                choices.append((f"app_{scope}", f"Allow {label} all windows of this running app for this turn"))
                summaries.extend(((scope, f"Window {scope}/turn"), (f"app_{scope}", f"App {scope}/turn")))
            if not read_only:
                choices.append(("control", "Allow reading, capturing and controlling this window for this turn"))
                choices.append((
                    "app_control", "Allow reading, capturing and controlling all windows of this running app for this turn",
                ))
                summaries.extend((("control", "Window control/turn"), ("app_control", "App control/turn")))
        request = ElicitationRequest(
            invocation.call_id, "cua_repl", invocation, elicitation_text(message, limit=65536),
            fields=(ElicitationField(
                "scope", action.replace("_", " ").capitalize(), notice, "string", True,
                choices=tuple(choices), choice_descriptions=tuple(summaries),
            ),),
        )
        try:
            async with asyncio.timeout(_APPROVAL_TIMEOUT) as deadline:
                self._dialog = asyncio.create_task(dialog.request_elicitation(request))
                answer = await self._dialog
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            return "cancel"
        except (TimeoutError, OSError, RuntimeError):
            return "cancel"
        finally:
            self._dialog = None
        if deadline.expired() or not current() or self._blocked:
            return "cancel"
        if not isinstance(answer, ElicitationResponse) or answer.action not in ("accept", "cancel", "decline"):
            return "decline"
        try:
            request.validate_response(answer)
        except (TypeError, ValueError):
            return "decline"
        if answer.action != "accept":
            return answer.action
        choice = dict(answer.content)["scope"]
        if choice in ("scripts", "list", "computer") and action == "script":
            self._scripts = True
        if choice in ("list", "computer"):
            self._window_scope = "computer" if choice == "computer" else "list"
        if choice == "origin":
            self._origins.add(operation.origin)
        if isinstance(choice, str) and operation.target and choice != "once":
            target = "" if choice.startswith("app_") else operation.target
            self._access[operation.app, target] = choice.removeprefix("app_")
        return "accept"


if __name__ == '__main__':
    pass
