# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import enum
from dataclasses import dataclass

from agent.domain.tool_policy import (
    CUA_REPL_JS_RESET_TOOL,
    CUA_REPL_JS_TOOL,
)


class ToolDisplayKind(enum.Enum):
    """描述工具结果在共享展示层中的内容类型。"""

    GENERIC = "generic"
    SHELL = "shell"
    STDIN = "stdin"
    JAVASCRIPT = "javascript"
    JAVASCRIPT_RESET = "javascript_reset"
    PATCH = "patch"
    COMPUTER = "computer"


@dataclass(frozen=True, slots=True)
class ToolDisplaySpec:
    """描述工具展示和历史记录所需的稳定策略。"""

    kind: ToolDisplayKind
    two_stage: bool = False
    source_field: str | None = None
    display_name: str | None = None


_GENERIC_SPEC = ToolDisplaySpec(
    ToolDisplayKind.GENERIC,
    two_stage=True,
)

_TOOL_DISPLAY_SPECS = {
    "computer": ToolDisplaySpec(ToolDisplayKind.COMPUTER, two_stage=True),
    "shell_command": ToolDisplaySpec(
        ToolDisplayKind.SHELL,
        two_stage=True,
    ),
    "exec_command": ToolDisplaySpec(ToolDisplayKind.SHELL),
    "write_stdin": ToolDisplaySpec(ToolDisplayKind.STDIN),
    "apply_patch": ToolDisplaySpec(
        ToolDisplayKind.PATCH,
        two_stage=True,
    ),
    CUA_REPL_JS_TOOL: ToolDisplaySpec(
        ToolDisplayKind.JAVASCRIPT,
        two_stage=True,
        source_field="code",
        display_name="cua_repl.js",
    ),
    CUA_REPL_JS_RESET_TOOL: ToolDisplaySpec(
        ToolDisplayKind.JAVASCRIPT_RESET,
        display_name="cua_repl.js_reset",
    ),
    "view_image": ToolDisplaySpec(ToolDisplayKind.GENERIC),
}

NATIVE_TOOL_NAMES = frozenset(
    name
    for name, spec in _TOOL_DISPLAY_SPECS.items()
    if spec.kind is not ToolDisplayKind.GENERIC
)


def tool_display_spec(name: str) -> ToolDisplaySpec:
    """返回工具在展示、历史和交互层共用的策略。"""

    normalized = str(name or "").strip()
    return _TOOL_DISPLAY_SPECS.get(normalized, _GENERIC_SPEC)


def is_two_stage_tool(name: str) -> bool:
    """判断工具是否需要分别记录开始和完成阶段。"""

    return tool_display_spec(name).two_stage


def uses_native_tool_view(name: str) -> bool:
    """判断工具是否使用结构化原生工具视图。"""

    return tool_display_spec(name).kind is not ToolDisplayKind.GENERIC


if __name__ == '__main__':
    pass
