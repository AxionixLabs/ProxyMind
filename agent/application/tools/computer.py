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
from agent.ports import desktop_contract as wire
from agent.ports.approvals import ApprovalCoordinatorPort
from agent.ports.desktop import (
    ActivateDesktopWindow,
    DesktopBounds,
    DesktopClick,
    DesktopCommand,
    DesktopDrag,
    DesktopError,
    DesktopExecutionPort,
    DesktopInput,
    DesktopInputResult,
    DesktopInvoke,
    DesktopKey,
    DesktopMove,
    DesktopObservation,
    DesktopOperation,
    DesktopPoint,
    DesktopResult,
    DesktopScope,
    DesktopScroll,
    DesktopSetValue,
    DesktopText,
    DesktopWindows,
    ListDesktopWindows,
    ObserveDesktopWindow,
    ValidateDesktopObservation,
)
from agent.protocol.json_value import ThawedJsonValue


_FIELDS = {
    "list_windows": (), "reset": (), "activate": ("window",),
    "observe": ("window", "screenshot"), "validate_observation": ("window", "observation"),
    **{name: ("window", "observation", *fields) for name, fields in wire.OPERATION_FIELDS.items()},
}
_POINT_SCHEMA: dict[str, ThawedJsonValue] = {
    "type": "object", "properties": {"x": {"type": "integer", "minimum": 0, "maximum": wire.IMAGE_PIXELS},
                                     "y": {"type": "integer", "minimum": 0, "maximum": wire.IMAGE_PIXELS}},
    "required": ["x", "y"], "additionalProperties": False,
}
_ELEMENT_SCHEMA: dict[str, ThawedJsonValue] = {
    "type": "object", "properties": {"element": {"type": "integer", "minimum": 0, "maximum": wire.NODES - 1}},
    "required": ["element"], "additionalProperties": False,
}


def _action_schema(action: str, fields: tuple[str, ...]) -> dict[str, ThawedJsonValue]:
    """按动作约束目标种类和文本长度，只有替换控件值允许清空。"""
    properties: dict[str, ThawedJsonValue] = {"action": {"const": action}}
    if action in ("invoke", "set_value"):
        properties["target"] = _ELEMENT_SCHEMA
    if action in ("move", "scroll"):
        properties["target"] = _POINT_SCHEMA
    if action == "type_text":
        properties["text"] = {"minLength": 1}
    if action == "drag":
        properties["duration_ms"] = {"minimum": wire.DRAG_MIN_MS}
    return {"properties": properties, "required": ["action", *fields], "maxProperties": len(fields) + 1}


def _input_schema(allowed_keys: frozenset[str]) -> dict[str, ThawedJsonValue]:
    """仅向模型声明当前宿主可提交的按键。"""
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(_FIELDS)},
            "window": {"type": "string", "minLength": 1, "maxLength": 64},
            "screenshot": {"type": "boolean"},
            "observation": {"type": "string", "minLength": 1, "maxLength": 64},
            "target": {"oneOf": [_POINT_SCHEMA, _ELEMENT_SCHEMA]},
            "start": _POINT_SCHEMA, "end": _POINT_SCHEMA,
            "button": {"type": "string", "enum": list(wire.MOUSE_BUTTONS)},
            "count": {"type": "integer", "minimum": 1, "maximum": 2},
            "duration_ms": {"type": "integer", "minimum": 0, "maximum": wire.DURATION_MS},
            "delta_x": {"type": "integer", "minimum": -wire.SCROLL_DELTA, "maximum": wire.SCROLL_DELTA},
            "delta_y": {"type": "integer", "minimum": -wire.SCROLL_DELTA, "maximum": wire.SCROLL_DELTA},
            "keys": {"type": "array", "minItems": 1, "maxItems": wire.KEY_COUNT, "uniqueItems": True,
                     "items": {"type": "string", "enum": sorted(allowed_keys)}},
            "text": {"type": "string", "maxLength": wire.TEXT_UNITS},
        },
        "required": ["action"],
        "additionalProperties": False,
        "oneOf": [_action_schema(action, fields) for action, fields in _FIELDS.items()],
    }


def _reference(arguments: dict[str, ThawedJsonValue], name: str) -> str:
    """收窄有界的不透明引用，不接受空值或隐式类型转换。"""
    value = arguments.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        raise ValueError(f"{name} must be a non-empty reference of at most 64 characters")
    return value


def _command(arguments: dict[str, ThawedJsonValue], allowed_keys: frozenset[str]) -> DesktopCommand | None:
    """按动作验证完整字段集合，None 仅代表关闭会话的 reset。"""
    action = arguments.get("action")
    if not isinstance(action, str) or action not in _FIELDS or set(arguments) != {"action", *_FIELDS[action]}:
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
    return DesktopInput(_reference(arguments, "window"), _reference(arguments, "observation"), _operation(action, arguments, allowed_keys))


def _integer(value: ThawedJsonValue, minimum: int, maximum: int) -> int:
    """限制整数字段，不把布尔值当作坐标或次数。"""
    if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
        raise ValueError(f"Expected an integer in {minimum}..{maximum}")
    return value


def _point(value: ThawedJsonValue) -> DesktopPoint:
    """只接受当前观察截图中的有界像素坐标。"""
    if not isinstance(value, dict) or set(value) != {"x", "y"}:
        raise ValueError("Expected screenshot coordinates {x, y}")
    return DesktopPoint(_integer(value["x"], 0, wire.IMAGE_PIXELS), _integer(value["y"], 0, wire.IMAGE_PIXELS))


def _operation(action: str, arguments: dict[str, ThawedJsonValue], allowed_keys: frozenset[str]) -> DesktopOperation:
    """把完整输入参数转换为具名值，拒绝未定义目标与按键。"""
    if action in ("invoke", "set_value"):
        raw = arguments["target"]
        if not isinstance(raw, dict) or set(raw) != {"element"}:
            raise ValueError("Expected a control target {element}")
        index = _integer(raw["element"], 0, wire.NODES - 1)
        return DesktopInvoke(index) if action == "invoke" else DesktopSetValue(index, _text(arguments["text"], allow_empty=True))
    if action == "click":
        raw = arguments["target"]
        target = _integer(raw["element"], 0, wire.NODES - 1) if isinstance(raw, dict) and set(raw) == {"element"} else _point(raw)
        button = arguments["button"]
        if button == "left" or button == "right" or button == "middle":
            return DesktopClick(target, button, _integer(arguments["count"], 1, 2))
        raise ValueError("Invalid mouse button")
    if action == "move":
        return DesktopMove(_point(arguments["target"]), _integer(arguments["duration_ms"], 0, wire.DURATION_MS))
    if action == "drag":
        return DesktopDrag(_point(arguments["start"]), _point(arguments["end"]), _integer(arguments["duration_ms"], wire.DRAG_MIN_MS, wire.DURATION_MS))
    if action == "scroll":
        x, y = _integer(arguments["delta_x"], -wire.SCROLL_DELTA, wire.SCROLL_DELTA), _integer(arguments["delta_y"], -wire.SCROLL_DELTA, wire.SCROLL_DELTA)
        if x == y == 0:
            raise ValueError("Scroll requires a nonzero delta")
        return DesktopScroll(_point(arguments["target"]), x, y)
    if action == "press_key":
        values = arguments["keys"]
        if not isinstance(values, list) or not 1 <= len(values) <= wire.KEY_COUNT:
            raise ValueError("Expected one to four named keys")
        keys: list[str] = []
        for value in values:
            if not isinstance(value, str) or value not in allowed_keys or value in keys:
                raise ValueError("Unsupported or duplicate key")
            keys.append(value)
        return DesktopKey(tuple(keys))
    if action == "type_text":
        return DesktopText(_text(arguments["text"], allow_empty=False))
    raise ValueError("Unsupported input action")


def _text(value: ThawedJsonValue, *, allow_empty: bool) -> str:
    """按原生文本单位限制长度，禁止空字符及不完整的代理对。"""
    if (not isinstance(value, str) or (not allow_empty and not value) or "\0" in value or len(value) > wire.TEXT_UNITS
            or len(value.encode("utf-16-le")) > 2 * wire.TEXT_UNITS):
        raise ValueError(f"Expected {0 if allow_empty else 1}..{wire.TEXT_UNITS} UTF-16 units without NUL")
    return value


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
            "coordinateSpace": result.coordinate_space,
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
        name="computer", input_schema=_input_schema(allowed_keys), handler=handle,
        description=(
            "观察本机桌面窗口。list_windows 枚举；observe 必须传 window 和 screenshot 布尔值；"
            "validate_observation 校验 window 与 observation；reset 关闭本会话桌面进程并作废引用。"
            "每次输入必须传 window 和最新 observation。优先用节点 actions 明确列出的 invoke 调用按钮或 set_value 整体替换文本框的值，"
            f"两者只接受 target:{{element:控件index}}，可以在后台执行，无需 activate。set_value 必填 text，空串清空，最多 {wire.TEXT_UNITS} 个 UTF-16 单元。"
            "activate 显式激活 window。click/move/drag/scroll 要求目标窗口 foreground，press_key/type_text 还须确认焦点。"
            "macOS 的坐标操作使用独立窗口指针，不移动用户鼠标。失败或结果未知时禁止改用系统鼠标重试。"
            "输入或激活返回成功后必须重新 observe 验证应用结果。eventsSubmitted 仅表示提交次数，effect 为 confirmed 时 verified=true，仅表示文本读回一致，"
            "mismatch 表示读回不同，unverifiable 表示无法确认。失败时参考 nextAction 重新观察、枚举或停止。不得自动改用其他输入方式或重复提交。"
            "click 的 target 为 {element:控件index} 或 {x,y}；其他指针动作使用截图像素坐标，必须来自 screenshot=true 的观察。"
            "坐标原点是截图左上角，x<image.width、y<image.height；bounds.x/y 是屏幕位置，不要加到截图坐标上。"
            "选择控件必须检查 enabled=true、offscreen=false、password=false；不可点击禁用子控件，应观察并选择实际可交互的父控件。"
            "激活失败后不得继续按键，按 nextAction 处理。"
            "click 必填 button(left/right/middle)、count(1/2)；move 使用 target:{x,y} 从当前位置移动，不接受 start/end。"
            f"move/drag 必填 duration_ms(0..{wire.DURATION_MS}，drag至少{wire.DRAG_MIN_MS})；仅 drag 使用 start:{{x,y}}、end:{{x,y}}。"
            f"scroll 必填 delta_x/delta_y(-{wire.SCROLL_DELTA}..{wire.SCROLL_DELTA}，正数向右/上)；press_key 使用大写 keys 数组，如 ['CTRL','A']；type_text 使用 text。"
            "用户指定 computer/UI 操作时使用本工具完成，不改用 shell 操作文件。"
            f"引用不能跨会话使用，观察完成后有效期 {wire.OBSERVATION_SECONDS} 秒；窗口或目标控件变化后须重新观察。失败输入不得自动重放。"
            "桌面会话在同一 sid 内跨调用保持，观察不能跨轮使用。有输入权限时，首次获准使用后各屏持续泛光，"
            "包括截图和思考间隙。燕子标记操作位置，靠近系统光标时自动避让。"
            "desktop_busy 表示桌面控制或预览正在使用中，不要抢占或重复提交。"
            "input_busy 表示动作开始前检测到按键占用，未执行输入；松开后重新观察，无需 reset。"
            "仅用户按 Esc 触发人工接管。input_interrupted 表示输入中断或投递结果不确定。"
            "收到 user_interrupted、input_interrupted 或 input_stopped 后立即停止本轮桌面调用，禁止自行 reset 或重试。"
            "JS 中用 await computer.listWindows() 列窗，选定窗口后 var target=computer.window(windowRef),view=await target.observe({screenshot:true}); "
            "await host.emitImage(view.result); 用 view.Nodes 或 view.subtree(0,0,6) 读取结构。"
            "var b=await view.getByRole('button',{name:'确定'}); 唯一匹配且提供 click 时才用 await b.click()。"
            "Role 保留原值，SemanticRole 跨平台一致。文本框按可用方法调用 fill(text)。"
            "用 await view.click(x,y) 按截图像素点击。每张观察只允许一次输入，切换轮次或再次观察后须使用新对象。"
            "delivery 只说明投递，effect 说明核验结果。用 await target.verify({text:'完成'}) 单次核验，或 await target.waitFor({text:'完成'},3) 有限等待。"
            "接口不可用时可通过 host.tool('computer',args) 显式请求，读取 result.data。失败抛异常，禁止换通道重试。"
            "JS 顶层使用可重复声明的 var，辅助函数先定义后调用；不预写包含未知界面的连续操作。"
        ),
        meta={"hidden": False, "domain": "client", "class": "action"},
    )]


if __name__ == '__main__':
    pass
