# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""宿主只在当前本地轮次内记住用户明确授予的脚本和设备范围。"""

import asyncio
import re
import sys
import typing
from dataclasses import (
    dataclass,
    field,
)

from agent.application.mcp.elicitation import elicitation_text
from agent.domain.mcp_elicitation import (
    ElicitationField,
    ElicitationRequest,
    McpInvocation,
)
from agent.domain.policies import PermissionSettings
from agent.ports.mcp_elicitation import McpElicitationHandler
from agent.protocol.json_value import ThawedJsonValue

Payload = dict[str, ThawedJsonValue]
Verdict = typing.Literal["accept", "cancel", "decline"]
_APPROVAL_TIMEOUT = 90
_WINDOW = frozenset({
    "activate", "observe", "screenshot", "invoke", "set_value", "type_text",
    "press_key", "click", "move", "drag", "scroll",
})
_DESKTOP = frozenset({"list_windows", "reset", "find_app", "launch_app", "request_input"})
_SENSITIVE = re.compile(
    r"\b(send|submit|purchase|buy|pay|transfer|delete|erase|remove|publish|sign in|password|"
    r"confirm|authorize|upload|install|share|allow|grant|checkout|order)\b|"
    r"发送|提交|购买|付款|支付|转账|删除|清空|移除|发布|登录|密码|确认|授权|上传|安装|分享|允许|下单",
    re.IGNORECASE,
)


def _identifier(value: ThawedJsonValue) -> str:
    """只接受有界、非空的调用或目标标识。"""
    if not isinstance(value, str) or not value.strip() or len(value) > 512 or not value.isprintable():
        raise ValueError("Invalid Sky identity")
    return value


def _requires_confirmation(action: str, info: Payload) -> bool:
    """无法从原生控件判断用途的输入和可能提交或外发的操作不沿用窗口授权。"""
    if action in {"click", "drag", "type_text", "page_script", "request_input", "launch_app"}:
        return True
    if action == "press_key":
        keys = info.get("keys")
        return not isinstance(keys, list) or len(keys) != 1 or keys[0] not in (
            "LEFT", "RIGHT", "UP", "DOWN", "TAB", "HOME", "END", "PAGEUP", "PAGEDOWN",
        )
    if action in {"invoke", "set_value"}:
        label = info.get("control")
        return not isinstance(label, str) or not label.strip() or bool(_SENSITIVE.search(label))
    return False


@dataclass(slots=True)
class SkyAuthorization:
    """每个已验证的内置连接使用独立的临时授权，不写入会话、回执或通用工具策略。"""

    computer: bool
    browser: bool
    _turn: tuple[str, str] | None = None
    _session: str = ""
    _retired: set[str] = field(default_factory=set)
    _calls: set[str] = field(default_factory=set)
    _call: str = ""
    _step: int = 0
    _pending: bool = False
    _blocked: bool = False
    _scripts: bool = False
    _list: bool = False
    _first_window: bool = False
    _window: str = ""
    _access: str = ""

    def _reset_desktop(self) -> None:
        """撤销窗口和列举权限，不影响当前脚本的执行状态。"""
        self._list = self._first_window = False
        self._window = self._access = ""

    def _admit(self, active: tuple[str, str], info: Payload) -> tuple[str, str]:
        """核对内外层身份、工作进程代次和单个脚本内的严格操作顺序。"""
        if (type(info.get("version")) is not int or info.get("version") != 1
                or (info.get("threadId"), info.get("turnId")) != active
                or info.keys() - {"version", "threadId", "turnId", "callId", "session", "step",
                                  "action", "target", "control", "keys"}):
            raise ValueError("Invalid Sky authorization envelope")
        call, session = _identifier(info.get("callId")), _identifier(info.get("session"))
        action, step = _identifier(info.get("action")), info.get("step")
        if type(step) is not int:
            raise ValueError("Missing Sky step")
        if self._turn is not active:
            self._turn, self._session = active, ""
            self._calls.clear()
            self._retired.clear()
            self._blocked = False
        if self._blocked or session in self._retired:
            raise ValueError("Revoked Sky session")
        if action == "script":
            if step != 0 or call in self._calls:
                raise ValueError("Repeated Sky script")
            if self._session != session:
                self._retired.add(self._session)
                self._session, self._scripts = session, False
                self._reset_desktop()
            self._calls.add(call)
            self._call, self._step = call, 0
        elif session != self._session or call != self._call or step != self._step + 1:
            raise ValueError("Stale Sky step")
        self._step = step
        if action in _WINDOW and self.computer:
            return action, _identifier(info.get("target"))
        if (action == "script" or (self.computer and action in _DESKTOP)
                or (self.browser and action in {"browser", "page_script"})):
            return action, ""
        raise ValueError("Unsupported Sky capability")

    async def decide(
        self, active: tuple[str, str], current: typing.Callable[[], bool], info: Payload, message: str,
        invocation: McpInvocation, permissions: PermissionSettings, dialog: McpElicitationHandler | None,
    ) -> Verdict:
        """只有当前轮次仍有效且收到明确同意时才扩大授权，拒绝和超时终止后续请求。"""
        if self._pending or not current():
            return "cancel"
        self._pending = True
        result: Verdict = "decline"
        try:
            action, target = self._admit(active, info)
            if action == "reset":
                self._reset_desktop()
                result = "accept"
            else:
                result = await self._authorize(
                    action, target, info, message, invocation, permissions, dialog, current,
                )
            return result
        finally:
            self._pending = False
            if result != "accept":
                self._blocked = True
                self._scripts = False
                self._reset_desktop()

    async def _authorize(
        self, action: str, target: str, info: Payload, message: str, invocation: McpInvocation,
        permissions: PermissionSettings, dialog: McpElicitationHandler | None, current: typing.Callable[[], bool],
    ) -> Verdict:
        """按实际动作匹配能力，敏感动作只接受单次确认，窗口授权不可转移。"""
        sensitive = _requires_confirmation(action, info)
        read_only = permissions.sandbox_mode == "read-only"
        if read_only and (action in _WINDOW - {"observe", "screenshot"} or action in {"launch_app", "request_input"}):
            return "decline"
        if permissions.approval_policy == "never":
            return "accept" if permissions.preset == "full-access" and not sensitive else "decline"
        if target and self._first_window:
            self._first_window = False
            self._window, self._access = target, "control"
        if not sensitive and (
            action == "script" and self._scripts or action in {"list_windows", "find_app"} and self._list
            or target and self._window == target and (
                self._access == "control" or action == "observe" or self._access == "capture" and action == "screenshot"
            )
        ):
            return "accept"
        if dialog is None:
            return "decline"
        choices = [("once", "Allow")]
        summaries: list[tuple[str, str]] = []
        notice = ""
        if action == "script":
            choices.append(("scripts", "Allow scripts for this turn"))
            summaries.append(("scripts", "Scripts/turn"))
            notice = "Allow Sky to run this script?"
            message += "\nScripts can access the network."
            if self.computer:
                message += " Window listing includes app lookup, titles, positions, and process IDs."
                if sys.platform == "darwin":
                    message += " macOS may request Accessibility for all apps."
                choices.append(("list", "Allow scripts and window listing for this turn"))
                summaries.append(("list", "List + JS/turn"))
                if not read_only:
                    message += " Computer use includes listing windows, reading, capturing and controlling the first window used."
                    choices.append(("computer", "Allow scripts and computer use for this turn"))
                    summaries.append(("computer", "Control + JS/turn"))
        elif action in {"list_windows", "find_app"}:
            choices.append(("list", "Allow app lookup and window listing for this turn"))
            summaries.append(("list", "Apps + windows/turn"))
        elif target and not sensitive:
            if action in {"observe", "screenshot"}:
                choices.append(("capture", "Allow reading and capturing this window for this turn")
                               if action == "screenshot" else ("read", "Allow reading this window for this turn"))
            if not read_only:
                choices.append(("control", "Allow reading, capturing and controlling this window for this turn"))
        request = ElicitationRequest(
            invocation.call_id, "cua_repl", invocation, elicitation_text(message, limit=65536),
            fields=(ElicitationField(
                "scope", action.replace("_", " ").capitalize(), notice, "string", True,
                choices=tuple(choices), choice_descriptions=tuple(summaries),
            ),),
        )
        try:
            async with asyncio.timeout(_APPROVAL_TIMEOUT):
                answer = await dialog.request_elicitation(request)
        except TimeoutError:
            return "cancel"
        if not current():
            return "cancel"
        request.validate_response(answer)
        if answer.action != "accept":
            return answer.action
        choice = dict(answer.content)["scope"]
        if choice in ("scripts", "list", "computer") and action == "script":
            self._scripts = True
        if choice in ("list", "computer"):
            self._list = True
            self._first_window = choice == "computer"
        if isinstance(choice, str) and choice in ("read", "capture", "control"):
            self._window, self._access = target, choice
        return "accept"


if __name__ == '__main__':
    pass
