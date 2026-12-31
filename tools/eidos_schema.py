# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""从服务端 JSON Schema 生成客户端消费的响应和事件模型，无需安装内核开发包。"""

import json
import keyword
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(ROOT))

from metadata import const

# 仅列出宿主消费的顶层响应与事件，字段引用和联合分支从协议递归展开。
ROOTS = """
ThreadStartResponse ThreadResumeResponse ThreadReadResponse ThreadForkResponse ThreadCompactStartResponse
TurnStartResponse TurnInterruptResponse TurnSteerResponse ReviewStartResponse ThreadDeleteResponse
ThreadTurnsListResponse ThreadItemsListResponse ThreadShellCommandResponse QueuedSubmission ReviewTarget
ThreadGoalSetResponse ThreadGoalClearResponse ThreadGoalGetResponse ThreadGoalUpdatedNotification
ThreadGoalClearedNotification ThreadStatusChangedNotification ThreadTokenUsageUpdatedNotification
TurnCompletedNotification TurnDiffUpdatedNotification TurnPlanUpdatedNotification TurnStartedNotification
AgentMessageDeltaNotification ErrorNotification CommandExecutionOutputDeltaNotification
ItemGuardianApprovalReviewCompletedNotification ItemGuardianApprovalReviewStartedNotification
ThreadApproveGuardianDeniedActionResponse StrictReviewRequiredNotification
ConfigWarningNotification GuardianWarningNotification WarningNotification FileChangeOutputDeltaNotification
FuzzyFileSearchSessionUpdatedNotification FuzzyFileSearchSessionCompletedNotification
HookCompletedNotification HookStartedNotification HooksListResponse ItemCompletedNotification ItemStartedNotification
ListMcpServerStatusResponse McpServerOauthCallbackResponse McpServerOauthLoginCompletedNotification
McpServerOauthLoginResponse McpServerOauthLogoutResponse McpServerStatusUpdatedNotification
McpToolCallProgressNotification PlanDeltaNotification ReasoningSummaryPartAddedNotification
ReasoningSummaryTextDeltaNotification ReasoningTextDeltaNotification SkillsChangedNotification
SkillsExtraRootsSetResponse SkillsListResponse TerminalInteractionNotification CommandExecOutputDeltaNotification
CommandExecResizeResponse CommandExecResponse CommandExecTerminateResponse CommandExecWriteResponse
""".split()


def snake(name: str) -> str:
    """保持 JSON 别名，规范化 Python 标识符。"""
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()
    name = re.sub(r"\W", "_", name)
    if name[:1].isdigit():
        name = "value_" + name
    return name + "_" if keyword.iskeyword(name) else name


class Generator:
    """仅处理内核实际使用的结构，对不能表达的约束中止生成。"""

    def __init__(self, definitions: dict) -> None:
        """单次生成中每个定义只展开一次。"""
        self.definitions = definitions
        self.seen: set[str] = set()
        self.blocks: list[str] = []

    def field_type(self, spec: dict, name: str) -> str:
        """按结构生成嵌套类型，保留具名路径和联合模型。"""
        if spec is True:
            return "JsonValue"
        if "$ref" in spec:
            return self.emit(spec["$ref"].split("/")[-1])
        if "allOf" in spec:
            child, = spec["allOf"]
            return self.field_type(child, name)
        if "enum" in spec:
            return "Literal[" + ", ".join(map(repr, spec["enum"])) + "]"
        if "oneOf" in spec or "anyOf" in spec:
            variants = spec.get("oneOf", spec.get("anyOf"))
            if "properties" in spec:
                variants = [
                    {**part, "title": (spec.get("title", name) if "anyOf" in spec else "") + part.get("title", name + str(index)),
                     "properties": {**spec["properties"], **part["properties"]},
                     "required": spec.get("required", []) + part.get("required", [])}
                    for index, part in enumerate(variants)
                ]
            return " | ".join(dict.fromkeys(
                self.field_type(child, name + str(index)) for index, child in enumerate(variants)
            ))
        kind = spec.get("type")
        if isinstance(kind, list):
            return " | ".join(self.field_type({**spec, "type": part}, name) for part in kind)
        if kind == "array":
            return f"list[{self.field_type(spec['items'], name + 'Item')}]"
        if kind == "object":
            if "properties" in spec:
                return self.emit(spec.get("title", name), spec)
            extra = spec.get("additionalProperties")
            value = self.field_type(extra, name + "Value") if isinstance(extra, dict) else "JsonValue"
            return f"dict[str, {value}]"
        if kind is None and not spec.keys() - {"title", "description", "default"}:
            return "JsonValue"
        return {"integer": "int", "string": "str", "boolean": "bool", "number": "float", "null": "None"}[kind]

    def emit(self, name: str, spec: dict | None = None) -> str:
        """生成依赖优先的类型和字段，不展开无关接口。"""
        if name in self.seen:
            return name
        self.seen.add(name)
        if spec is None:
            spec = self.definitions[name]
        choices = spec.get("oneOf", [])
        values = spec.get("enum", [])
        if choices and all("enum" in child for child in choices):
            values = [item for child in choices for item in child["enum"]]
        if values:
            block = [f"class {name}(Enum):", *(f"    {snake(value)} = {value!r}" for value in values)]
        elif choices or "anyOf" in spec or spec.get("type") != "object":
            kind = self.field_type(spec, name)
            block = [f"class {name}(RootModel):", f"    root: {kind}"]
        else:
            block = [f"class {name}(Record):"]
            for key, field in spec.get("properties", {}).items():
                ident = snake(key)
                kind = self.field_type(field, name + key[:1].upper() + key[1:])
                default = ""
                if key not in spec.get("required", []):
                    value = field.get("default") if isinstance(field, dict) else None
                    if value is None and "None" not in kind:
                        kind += " | None"
                    default = repr(value)
                if key != ident:
                    default = f"Field({default + ', ' if default else ''}alias={key!r})"
                block.append(f"    {ident}: {kind}" + (" = " + default if default else ""))
            if len(block) == 1:
                block.append("    pass")
        self.blocks.append("\n".join(block))
        return name

    def generate(self) -> str:
        """服务端定义同时提供通知方法名，避免手动维护映射。"""
        for name in ROOTS:
            self.emit(name)
        methods = ["EVENTS: dict[str, type[Record]] = {"]
        for event in self.definitions["ServerNotification"]["oneOf"]:
            props = event["properties"]
            target = props["params"]["$ref"].split("/")[-1]
            if target in self.seen:
                methods.append(f"    {props['method']['enum'][0]!r}: {target},")
        methods.append("}")
        return "\n\n\n".join([HEADER, *self.blocks, "\n".join(methods), "if __name__ == '__main__':\n    pass"]) + "\n"


HEADER = f'''# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""由 tools/eidos_schema.py 从 Eidos v{const.KERNEL_PROTOCOL_VERSION} JSON Schema 生成，请勿手改。"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    RootModel,
)


class Record(BaseModel):
    model_config = ConfigDict(populate_by_name=True, validate_default=True)'''


if __name__ == "__main__":
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT.parent / "Eidos"
    exports = json.loads((source / "package.json").read_bytes())["exports"]
    schema = source / exports[f"./v{const.KERNEL_PROTOCOL_VERSION}.schema.json"]
    print(Generator(json.loads(schema.read_bytes())["definitions"]).generate(), end="")
