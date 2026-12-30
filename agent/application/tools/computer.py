# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import base64

from agent.application.tools.authorization import ToolTurnInterrupted
from agent.application.tools.context import ToolHandlerContext
from agent.application.tools.definitions import ClientTool
from agent.application.tools.results import (
    LocalToolResult,
    client_tool_result,
)
from agent.ports import desktop_codec
from agent.ports import desktop_contract as wire
from agent.ports.approvals import ApprovalCoordinatorPort
from agent.ports.desktop import (
    ActivateDesktopWindow,
    DesktopBounds,
    DesktopCommand,
    DesktopError,
    DesktopExecutionPort,
    DesktopInput,
    DesktopInputResult,
    DesktopObservation,
    DesktopResult,
    DesktopScope,
    DesktopWindows,
    ListDesktopWindows,
    ObserveDesktopWindow,
    ValidateDesktopObservation,
)
from agent.protocol.json_value import ThawedJsonValue


COMPUTER_JS_GUIDANCE = (
    "桌面操作只通过此 JS 工具中的 computer SDK 执行，每步由宿主独立授权。"
    "用户要求操作界面时不得改用 Shell 操作文件。先用 var rows=await computer.listWindows(); nodeRepl.write(rows) "
    "列窗，确认目标索引 i 后用 var target=computer.window(rows[i].ref) 绑定。"
    "var view=await target.observe({screenshot:true}); await host.emitImage(view.result); "
    "用 view.nodes 或 view.subtree(0,0,6) 读取控件。"
    "var b=await view.getByRole('button',{name:'确定'}); 唯一匹配且可用时才用 await b.click()。"
    "只操作启用、可见、非密码的控件，按 actions 选择方法，文本框可用时调用 fill(text)。"
    "坐标输入要求目标窗口在前台，按截图像素调用 await view.click(x,y)，不要加屏幕偏移。"
    f"观察最多有效 {wire.OBSERVATION_SECONDS} 秒，每次输入后、窗口变化或跨轮都须重新观察。"
    "delivery 仅表示投递，核对 effect 并重新观察；可用 await target.verify({text:'完成'}) 或 "
    "await target.waitFor({text:'完成'},3) 核验。不得重放失败或结果未知的输入。"
    "底层动作通过 await host.tool('computer',args) 调用，会使已有 SDK 观察失效。"
    "先传 {action:'observe',window:ref,screenshot:true}，输入必须带 window 和最新 result.data.observation。"
    "move/click/scroll 使用 target:{x,y}，click 还需 button 和 count，scroll 还需 delta_x/delta_y。"
    f"drag 用 start/end 代替 target，move/drag 需 duration_ms，最大 {wire.DURATION_MS}。"
    "按键和打字先确认焦点，press_key 传大写 keys 数组，type_text 传 text。失败时按 nextAction 处理。"
    "遇到 user_interrupted、input_interrupted 或 input_stopped 立即停止本轮桌面操作，不得重试、重置或换通道。"
)


def _reference(arguments: dict[str, ThawedJsonValue], name: str) -> str:
    """收窄有界的不透明引用，不接受空值或隐式类型转换。"""
    value = arguments.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        raise ValueError(f"{name} must be a non-empty reference of at most 64 characters")
    return value


def _command(arguments: dict[str, ThawedJsonValue], allowed_keys: frozenset[str]) -> DesktopCommand | None:
    """按动作验证完整字段集合，None 仅代表关闭会话的 reset。"""
    action = arguments.get("action")
    if not isinstance(action, str) or action not in wire.TOOL_FIELDS or set(arguments) != {"action", *wire.TOOL_FIELDS[action]}:
        raise ValueError("Unsupported computer action or fields")
    if action in ("list_windows", "reset"):
        return ListDesktopWindows() if action == "list_windows" else None
    if action == "observe":
        screenshot = arguments["screenshot"]
        if not isinstance(screenshot, bool):
            raise ValueError("screenshot must be a boolean")
        return ObserveDesktopWindow(_reference(arguments, "window"), screenshot)
    if action == "validate_observation":
        return ValidateDesktopObservation(_reference(arguments, "window"), _reference(arguments, "observation"))
    if action == "activate":
        return ActivateDesktopWindow(_reference(arguments, "window"))
    return DesktopInput(_reference(arguments, "window"), _reference(arguments, "observation"), desktop_codec.operation(action, arguments, allowed_keys))


async def _authorize(
    runtime: ToolHandlerContext,
    arguments: dict[str, ThawedJsonValue],
    coordinator: ApprovalCoordinatorPort | None,
) -> None:
    """使用本地桌面审批类别；启用开关和文件系统写权限不单独构成动作批准。"""
    turn = runtime.turn_context
    call_id = runtime.call_id
    if not call_id or not turn.turn_id:
        raise DesktopError("approval_identity_missing", "Desktop call and turn identity are required")
    if turn.permissions.preset == "full-access":
        return
    if turn.permissions.approval_policy == "never":
        raise DesktopError("approval_required", "Desktop operation requires approval under the current policy")
    if coordinator is None:
        raise DesktopError("approval_unavailable", "Desktop approval coordinator is unavailable")
    justification = f"执行桌面操作 {arguments['action']}，目标和输入参数以本次请求为准。"
    if arguments["action"] == "set_value":
        justification = "直接替换指定文本框的全部内容，空文本将清空该控件。窗口可以处于后台。"
    elif arguments["action"] == "invoke":
        justification = "直接调用指定按钮一次。窗口可以处于后台。"
    outcome = await coordinator.request_outcome({
        "kind": "computer", "tool": "computer", "id": f"desktop:{turn.sid}:{turn.turn_id}:{call_id}",
        "call_id": call_id, "sid": turn.sid, "turn_id": turn.turn_id,
        "cwd": turn.cwd, "environment_id": "desktop", "arguments": arguments,
        "available_decisions": ["accept", "decline", "cancel"],
        "justification": justification,
        "agent_id": turn.agent.agent_id, "agent_type": turn.agent.agent_type, "agent_depth": turn.agent.depth,
    })
    if outcome.decision == "cancel":
        if runtime.interrupt_turn is not None and await runtime.interrupt_turn(call_id):
            raise ToolTurnInterrupted("Desktop approval cancelled the turn")
        raise DesktopError("approval_cancelled", "Desktop operation was cancelled")
    if outcome.decision != "accept":
        raise DesktopError("approval_denied", "Desktop operation was not approved")


def _bounds(value: DesktopBounds) -> dict[str, ThawedJsonValue]:
    """把类型化坐标投影为工具结果中的具名矩形。"""
    return {"x": value.x, "y": value.y, "width": value.width, "height": value.height}


def _data(result: DesktopResult) -> dict[str, ThawedJsonValue]:
    """投影观察元数据，图像由附件路径单独交付。"""
    if isinstance(result, DesktopInputResult):
        return {"eventsSubmitted": result.events_submitted, "requiresObservation": result.requires_observation,
                "effect": result.effect, "verified": result.effect == "confirmed"}
    if isinstance(result, DesktopWindows):
        windows: list[ThawedJsonValue] = [{
            "window": value.reference, "title": value.title, "pid": value.pid,
            "bounds": _bounds(value.bounds), "displayScale": value.display_scale, "minimized": value.minimized,
            "foreground": value.foreground,
        } for value in result.windows]
        return {"windows": windows, "truncated": result.truncated}
    if isinstance(result, DesktopObservation):
        controls: list[ThawedJsonValue] = [{
            "index": value.index, "parent": value.parent, "name": value.name, "role": value.role,
            "automationId": value.automation_id, "enabled": value.enabled, "offscreen": value.offscreen,
            "password": value.password, "bounds": None if value.bounds is None else _bounds(value.bounds),
            "focused": value.focused, "actions": list(value.actions),
        } for value in result.controls]
        return {
            "window": result.window, "observation": result.reference, "capturedAt": result.captured_at,
            "bounds": _bounds(result.bounds), "displayScale": result.display_scale,
            "coordinateSpace": result.coordinate_space, "inputSupported": result.input_supported,
            "tree": {"nodes": controls, "truncated": result.tree_truncated, "error": result.tree_error},
            "image": None if result.image is None else {"width": result.image.width, "height": result.image.height},
        }
    return {}


def _failure(error: DesktopError) -> dict[str, ThawedJsonValue]:
    """给出恢复观察或停止的建议，禁止从不确定的结果推导重试或自动切换输入方式。"""
    code = error.code
    data: dict[str, ThawedJsonValue] = {"error": code}
    if error.stops_activity or code in {"approval_cancelled", "approval_denied"}:
        data["nextAction"] = "stop"
    elif code in {"stale_window", "window_unavailable", "transport_closed", "timeout", "protocol_error"}:
        data["nextAction"] = "list_windows"
    elif code in {"stale_observation", "window_changed", "control_changed", "control_disabled", "control_unavailable",
                  "invalid_target", "target_obscured", "focus_changed", "input_rejected"}:
        data["nextAction"] = "observe"
    return data


def computer_tools(
    executor: DesktopExecutionPort, *, approval_coordinator: ApprovalCoordinatorPort | None,
    allowed_keys: frozenset[str] = wire.MACOS_KEYS,
) -> list[ClientTool]:
    """构造单一桌面工具，执行前授权，调用级上下文不跨 Turn 保存。"""

    async def handle(arguments: dict[str, ThawedJsonValue], runtime: ToolHandlerContext) -> LocalToolResult:
        """校验并授权一次桌面观察，使用既有结构化结果和图片附件。"""
        try:
            command = _command(arguments, allowed_keys)
        except ValueError as error:
            return client_tool_result(tool="computer", ok=False, text=str(error), data={"error": "invalid_arguments"})
        turn = runtime.turn_context
        try:
            if command is None:
                await executor.reset_session(turn.sid, turn.desktop_activity)
                result = None
            else:
                turn.desktop_activity.require_open()
                await _authorize(runtime, arguments, approval_coordinator)
                result = await executor.execute(DesktopScope(turn.sid, turn.cwd, turn.permissions, turn.desktop_activity), command)
        except DesktopError as error:
            return client_tool_result(tool="computer", ok=False, text=f"{error.code}: {error.detail}",
                                      args=arguments, data=_failure(error))
        attachments: list[dict[str, ThawedJsonValue]] = []
        if isinstance(result, DesktopObservation) and result.image is not None:
            mime = result.image.mime_type
            extension = "png" if mime == "image/png" else "jpg"
            attachments.append({
                "kind": "image", "mime_type": mime, "filename": f"desktop-window.{extension}", "detail": "original",
                "data_url": f"data:{mime};base64," + base64.b64encode(result.image.content).decode("ascii"),
            })
        summary = f"Desktop {arguments['action']} completed."
        if isinstance(result, DesktopInputResult):
            summary = (f"Desktop {arguments['action']} submitted. Effect: {result.effect}. "
                       "Observe again to verify the application state. Do not replay.")
        return client_tool_result(tool="computer", ok=True, text=summary,
                                  args=arguments, data=_data(result), attachments=attachments)

    return [ClientTool(
        name="computer", input_schema=desktop_codec.input_schema(allowed_keys), handler=handle,
        description="脚本内的桌面观察与输入。每步校验窗口引用、观察和授权，失败输入不得重放。",
        meta={"hidden": False, "domain": "client", "class": "action"},
    )]


if __name__ == '__main__':
    pass
