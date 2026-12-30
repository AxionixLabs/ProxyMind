# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import replace

from agent.application.tools.authorization import (
    ExecutionAuthorizationError,
    reject_model_execution,
)
from agent.application.tools.coding_schemas import (
    CUA_REPL_JS_INPUT_SCHEMA,
    CUA_REPL_JS_RESET_INPUT_SCHEMA,
)
from agent.application.tools.computer import COMPUTER_JS_GUIDANCE
from agent.application.tools.context import (
    DESKTOP_DISPATCH_META_KEY,
    ToolHandlerContext,
)
from agent.application.tools.definitions import (
    ClientTool,
    ToolHandler,
)
from agent.application.tools.execution_results import (
    client_execution_failure,
    client_execution_result,
)
from agent.application.tools.results import LocalToolResult
from agent.domain.tool_policy import (
    CUA_REPL_JS_RESET_TOOL,
    CUA_REPL_JS_TOOL,
    KERNEL_ONLY_TOOLS,
)
from agent.ports.javascript import (
    JavaScriptExecution,
    JavaScriptExecutionError,
    JavaScriptExecutionPort,
    JavaScriptExecutionRequest,
    JavaScriptFailureKind,
    JavaScriptResetDisposition,
    NestedToolOutput,
)

__all__ = (
    "CUA_REPL_JS_TOOL_NAMES",
    "javascript_tools",
)


CUA_REPL_JS_TOOL_NAMES = frozenset({CUA_REPL_JS_TOOL, CUA_REPL_JS_RESET_TOOL})

CUA_REPL_JS_DESCRIPTION = (
    "在当前 sid 持有的持久 Node.js Kernel 中执行 JavaScript，支持顶层 await 和 fetch。"
    "请用用户的语言在 title 中简短描述本次要做的操作，避免预告执行结果。"
    "变量及对象跨 Cell、跨模型轮次保留。用 nodeRepl.write(...args) 或 console.log 显式输出，"
    "需要 JSON 时使用 nodeRepl.write(JSON.stringify(value))。"
    "先读取只读的 nodeRepl.capabilities。dynamicImport、hostTool 和 emitImage 分别表示 "
    "await import(...)、host.tool 和 host.emitImage 接口可用。接口可用不代表已获授权，"
    "执行 JS 不会自动获得桌面控制权。host.cwd、host.homeDir 和 host.tmpDir 分别提供"
    "工作目录、主目录和会话临时目录。"
    "顶层静态 import 不受支持；包和本地 .js/.mjs 文件应使用动态 import，本地模块会在每次"
    "执行时重新加载，顶层 binding 则保留到 reset。若名称已声明，应复用、重新赋值或换名，"
    "交互脚本优先用 var 避免重复 const/let 声明；辅助依赖先定义，旧函数不能访问后续 Cell 新增的词法变量。"
    "不要为持久代码包裹整段块作用域。Kernel 禁止 process、node:process、child_process、"
    "node:child_process、worker_threads 和 node:worker_threads。"
    "await host.tool(name, args) 只可调用本轮宿主允许的嵌套工具，沿用对应工具的参数校验、"
    "权限和审批流程。Shell、进程交互和图片文件读取使用本轮内核提供的原生工具，不能通过 host.tool 调用。"
    "调用成功返回 function_call_output。"
    "本地工具的结构化元数据始终读取 result.data（包括有图和无图）；result.output 是展示内容。"
    "成功返回的 function_call_output 没有顶层 ok；工具失败时 await host.tool 会抛异常，不要检查 result.ok。"
    "使用 await host.emitImage(value) 将图片附加到外层结果；它接受图片 data URL、单个 input_image、"
    "{bytes, mimeType, detail} 或仅含一张图片且不含文本的工具结果，并可在一个 Cell 中调用多次。"
    "host.tool 和 host.emitImage 的引用可跨 Cell 保存，但 Cell 结束后触发的异步回调没有有效"
    "执行上下文。文件写入遵守当前 read-only、workspace-write 或 danger-full-access 权限；只读模式"
    "仍允许写入 host.tmpDir。不要直接写 stdin/stdout/stderr。执行超时、活动执行被中断或 "
    "Kernel 异常退出会清空上下文；普通 Cell 或模型轮次结束不会。"
)


def javascript_tools(executor: JavaScriptExecutionPort, *, desktop: ToolHandler | None = None) -> list[ClientTool]:
    """构造持久 JavaScript 内核工具及其嵌套调用编排。"""

    async def cua_repl_js_handler(
        arguments: dict[str, typing.Any],
        runtime: ToolHandlerContext,
    ) -> LocalToolResult:
        """执行一个持久 JavaScript 单元。"""
        try:
            reject_model_execution(arguments)
            args = _cua_repl_js_arguments(arguments)
        except ExecutionAuthorizationError as error:
            return _authorization_failure(
                executor,
                tool=CUA_REPL_JS_TOOL,
                arguments=arguments,
                error=error,
            )

        dispatch_desktop = (runtime.meta or {}).get(DESKTOP_DISPATCH_META_KEY)

        async def call_nested_tool(
            tool_name: str,
            tool_arguments: dict[str, typing.Any],
            call_id: str,
        ) -> NestedToolOutput:
            """在当前 Turn 的工具生命周期内执行嵌套调用。"""
            if tool_name == "computer":
                if desktop is None or not callable(dispatch_desktop) or not call_id.strip():
                    raise RuntimeError("desktop is unavailable in this turn")
                return await dispatch_desktop(desktop, tool_arguments, replace(runtime, call_id=call_id))
            if tool_name in KERNEL_ONLY_TOOLS or tool_name in CUA_REPL_JS_TOOL_NAMES:
                raise RuntimeError(f"tool is unavailable in this turn: {tool_name}")
            if runtime.nested_tool_dispatch is None:
                raise RuntimeError("nested tool dispatch is unavailable")
            return await runtime.nested_tool_dispatch(
                tool_name,
                tool_arguments,
                call_id,
            )

        turn = runtime.turn_context
        try:
            execution = await executor.execute(
                request=JavaScriptExecutionRequest(
                    session_id=turn.sid,
                    code=str(args["code"]),
                    cwd=turn.cwd,
                    access_mode=turn.permissions.sandbox_mode,
                    timeout_ms=int(args["timeout_ms"]),
                    computer_turn=turn.turn_id if desktop is not None and callable(dispatch_desktop) else None,
                ),
                call_tool=call_nested_tool,
            )
        except JavaScriptExecutionError as error:
            result = _javascript_failure_result(
                "cua_repl_js_execution_failed",
                error,
            )
        else:
            result = _javascript_execution_result(execution)
        return client_execution_result(
            tool=CUA_REPL_JS_TOOL,
            arguments=args,
            result=result,
            target=executor.agent_id,
        )

    async def cua_repl_js_reset_handler(
        arguments: dict[str, typing.Any],
        runtime: ToolHandlerContext,
    ) -> LocalToolResult:
        """重置当前会话的 JavaScript 内核。"""
        try:
            reject_model_execution(arguments)
            args = _cua_repl_js_reset_arguments(arguments)
        except ExecutionAuthorizationError as error:
            return _authorization_failure(
                executor,
                tool=CUA_REPL_JS_RESET_TOOL,
                arguments=arguments,
                error=error,
            )

        try:
            disposition = await executor.reset_session(runtime.turn_context.sid)
        except JavaScriptExecutionError as error:
            result = _javascript_failure_result(
                "cua_repl_js_reset_failed",
                error,
            )
        else:
            result = {
                "ok": True,
                "text": "JavaScript kernel reset.",
                "data": {
                    "reset": disposition is JavaScriptResetDisposition.RESET,
                },
                "logs": [],
            }
        return client_execution_result(
            tool=CUA_REPL_JS_RESET_TOOL,
            arguments=args,
            result=result,
            target=executor.agent_id,
        )

    return [
        ClientTool(
            name=CUA_REPL_JS_TOOL,
            description=CUA_REPL_JS_DESCRIPTION + ("\n" + COMPUTER_JS_GUIDANCE if desktop is not None else ""),
            input_schema=CUA_REPL_JS_INPUT_SCHEMA,
            meta={"hidden": False, "domain": "coding", "class": "shell"},
            handler=cua_repl_js_handler,
        ),
        ClientTool(
            name=CUA_REPL_JS_RESET_TOOL,
            description=(
                "重置当前对话会话的持久 JavaScript 内核。下次调用 cua_repl_js 时会按需启动"
                "新的 Node.js 进程，之前定义的变量和对象将不可用。"
            ),
            input_schema=CUA_REPL_JS_RESET_INPUT_SCHEMA,
            meta={"hidden": False, "domain": "coding", "class": "shell"},
            handler=cua_repl_js_reset_handler,
        ),
    ]


def _cua_repl_js_arguments(arguments: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """校验并补齐 JavaScript 单元参数。"""
    properties = CUA_REPL_JS_INPUT_SCHEMA["properties"]
    extra = set(arguments).difference(properties)
    if extra:
        raise ExecutionAuthorizationError(
            "canonical_contract_invalid",
            f"cua_repl_js arguments contain unsupported fields: {sorted(extra)}",
        )

    code = arguments.get("code")
    if not isinstance(code, str):
        raise ExecutionAuthorizationError(
            "canonical_contract_invalid",
            "cua_repl_js code must be a string",
        )

    title = arguments.get("title", "")
    if not isinstance(title, str):
        raise ExecutionAuthorizationError(
            "canonical_contract_invalid",
            "cua_repl_js title must be a string",
        )
    title = title.strip()

    timeout_ms = arguments.get("timeout_ms", properties["timeout_ms"]["default"])
    if (
        isinstance(timeout_ms, bool)
        or not isinstance(timeout_ms, int)
        or timeout_ms < 0
    ):
        raise ExecutionAuthorizationError(
            "canonical_contract_invalid",
            "cua_repl_js timeout_ms must be a non-negative integer",
        )
    args = {"code": code, "timeout_ms": timeout_ms}
    if title:
        args["title"] = title
    return args


def _cua_repl_js_reset_arguments(
    arguments: dict[str, typing.Any],
) -> dict[str, typing.Any]:
    """校验 JavaScript 内核重置参数。"""
    if arguments:
        raise ExecutionAuthorizationError(
            "canonical_contract_invalid",
            "cua_repl_js_reset arguments contain unsupported fields: "
            f"{sorted(arguments)}",
        )
    return {}


def _authorization_failure(
    executor: JavaScriptExecutionPort,
    *,
    tool: str,
    arguments: dict[str, typing.Any],
    error: ExecutionAuthorizationError,
) -> LocalToolResult:
    """把 JavaScript 参数门禁失败投影为稳定工具结果。"""
    return client_execution_failure(
        tool=tool,
        arguments={
            key: value
            for key, value in arguments.items()
            if key != "execution"
        },
        target=executor.agent_id,
        reason=error.reason,
        details={
            "tool": tool,
            "error": "execution_policy_blocked",
            "detail": error.detail,
        },
    )


def _javascript_execution_result(
    execution: JavaScriptExecution,
) -> dict[str, typing.Any]:
    """把 Sidecar 结果投影为既有本地工具结果信封。"""
    output = _clip_javascript_output(execution.output)
    return {
        "ok": True,
        "text": output or "JavaScript cell completed.",
        "attachments": list(execution.attachments),
        "data": {
            "output": output,
            "output_truncated": output != execution.output,
        },
        "logs": [],
    }


def _javascript_failure_result(
    reason: str,
    error: JavaScriptExecutionError,
) -> dict[str, typing.Any]:
    """把 Sidecar 失败投影为既有本地工具失败信封。"""
    detail = error.detail.strip() or type(error).__name__
    text = f"native coding failed: {reason}"
    data = {
        "reason": reason,
        "error": detail,
        "failure_context": {"error": detail},
    }
    # 进程退出和协议故障可能包含宿主诊断或 stderr，模型和展示层只共享单元自身的错误摘要。
    if error.kind in {JavaScriptFailureKind.RUNTIME_ERROR, JavaScriptFailureKind.EXECUTION_TIMEOUT}:
        summary = _clip_javascript_output(detail.partition("\n")[0], max_chars=1024)
        public_summary = "".join(char if char.isprintable() else " " for char in summary)
        data["error_summary"] = public_summary
        text += " · " + public_summary
    return {
        "ok": False,
        "text": text,
        "attachments": [],
        "data": data,
        "logs": [],
    }


def _clip_javascript_output(text: str, *, max_chars: int = 24000) -> str:
    """按既有工具上限截断 JavaScript 显式输出。"""
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n...[truncated {len(text) - max_chars} chars]"


if __name__ == '__main__':
    pass
