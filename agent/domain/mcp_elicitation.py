# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import datetime
import math
import re
import typing
from dataclasses import (
    dataclass,
    field,
    replace,
)
from urllib.parse import urlsplit

FormValue: typing.TypeAlias = str | int | float | bool | tuple[str, ...]
ElicitationAction: typing.TypeAlias = typing.Literal["accept", "decline", "cancel"]
FieldKind: typing.TypeAlias = typing.Literal["string", "integer", "number", "boolean", "array"]
ELICITATION_TEXT_LIMIT = 4096
OTHER_OPTION_LABEL = "None of the above"


@dataclass(frozen=True, slots=True)
class McpInvocation:
    """绑定本地调用身份和冻结交互策略；不生成远端 Effect 或工具审批事实。"""

    session_id: str
    turn_id: str
    call_id: str
    agent_id: str
    allow_elicitation: bool = True

    def __post_init__(self) -> None:
        """拒绝不能定位到具体调用的交互来源。"""
        if not all(value.strip() for value in (self.session_id, self.turn_id, self.call_id, self.agent_id)):
            raise ValueError("MCP invocation identity is required")


@dataclass(frozen=True, slots=True)
class ElicitationField:
    """保存边界已验证的扁平字段；字段值只在当前展示和应答范围内存活。"""

    name: str
    title: str
    description: str
    kind: FieldKind
    required: bool
    choices: tuple[tuple[str, str], ...] = ()
    default: FormValue | None = None
    minimum: float | None = None
    maximum: float | None = None
    min_length: int = 0
    max_length: int = ELICITATION_TEXT_LIMIT
    min_items: int = 0
    max_items: int = 64
    format: str | None = None
    choice_descriptions: tuple[tuple[str, str], ...] = ()
    allow_other: bool = False

    def validate(self, value: FormValue) -> None:
        """验证用户输入的真实类型和已声明约束，错误不包含输入正文。"""
        valid = False
        if self.kind == "boolean":
            valid = isinstance(value, bool)
        elif self.kind in ("integer", "number"):
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                try:
                    finite = math.isfinite(value)
                except OverflowError:
                    finite = False
                valid = finite and (self.kind != "integer" or isinstance(value, int))
                valid = valid and (self.minimum is None or value >= self.minimum) and (self.maximum is None or value <= self.maximum)
        elif self.kind == "string" and isinstance(value, str):
            valid = self.min_length <= len(value) <= self.max_length
            valid = valid and (not self.choices or self.allow_other or value in dict(self.choices))
            if valid and self.format is not None:
                valid = _valid_format(value, self.format)
        elif self.kind == "array" and isinstance(value, tuple):
            valid = self.min_items <= len(value) <= self.max_items and len(set(value)) == len(value)
            valid = valid and all(item in dict(self.choices) for item in value)
        if not valid:
            raise ValueError("Value does not match the requested field constraints")


def _valid_format(value: str, format_name: str) -> bool:
    """对支持的普通信息格式执行有界验证，不访问网络或加载外部 schema。"""
    try:
        if format_name == "email":
            return re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value) is not None
        if format_name == "uri":
            return bool(urlsplit(value).scheme) and not any(character.isspace() for character in value)
        if format_name == "date":
            return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)) and bool(datetime.date.fromisoformat(value))
        if format_name == "date-time":
            parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
            return "T" in value and parsed.tzinfo is not None
    except ValueError:
        return False
    return False


@dataclass(frozen=True, slots=True)
class ElicitationRequest:
    """描述一次本地表单或内核提问，保留展示来源和调用身份，不进入线上审批协议。"""

    request_id: str
    server: str
    invocation: McpInvocation
    message: str
    fields: tuple[ElicitationField, ...] | None = None
    url: str | None = None
    url_host: str | None = None
    elicitation_id: str | None = None
    origin: typing.Literal["mcp", "user_input"] = "mcp"
    is_blocking: bool = True

    def validate_response(self, response: "ElicitationResponse") -> None:
        """在发送前再次核对结果，拒绝未知字段、重复字段及非 accept 的数据。"""
        if response.on_sent is not None and (
            self.origin != "user_input" or not self.fields
            or not (response.action == "accept" or (response.action == "decline" and not self.is_blocking))
        ):
            raise ValueError("Only submitted questions can receive a delivery notification")
        if response.action != "accept" or self.fields is None:
            if response.content or response.notes or response.other_answers:
                raise ValueError("This elicitation response cannot contain form data")
            return
        values = dict(response.content)
        if len(values) != len(response.content) or values.keys() - {field.name for field in self.fields}:
            raise ValueError("Unknown or duplicate elicitation field")
        notes = dict(response.notes)
        if notes and (self.origin != "user_input" or len(notes) != len(response.notes) or notes.keys() - values.keys()):
            raise ValueError("Notes require a unique answered question")
        others = set(response.other_answers)
        if others and (
            self.origin != "user_input" or len(others) != len(response.other_answers)
            or others - values.keys() or others & notes.keys()
        ):
            raise ValueError("Other answers require a unique question and cannot carry a separate note")
        for field in self.fields:
            if field.name not in values:
                if field.required:
                    raise ValueError("A required field is missing")
            else:
                value = values[field.name]
                if field.name in others:
                    if field.kind != "string" or not field.choices or not field.allow_other:
                        raise ValueError("This question does not offer an Other option")
                    # 选择“其他”本身就是答案，附加说明可空，且不能借用同名预设选项的长度豁免。
                    replace(field, min_length=0).validate(value)
                    continue
                # 预设选项按内核原值回传，用户自填、备注和 MCP 表单仍受各自的输入上限约束。
                selected = (
                    value if self.origin == "user_input" and isinstance(value, str) and value in dict(field.choices)
                    else None
                )
                if self.origin == "user_input" and field.choices and selected is None:
                    raise ValueError("A custom answer must explicitly select Other")
                if selected is not None and len(selected) > field.max_length:
                    replace(field, max_length=len(selected)).validate(selected)
                else:
                    field.validate(value)
                if field.name in notes:
                    note = notes[field.name]
                    if (
                        selected is None or not isinstance(note, str) or not note.strip() or len(note) > ELICITATION_TEXT_LIMIT
                    ):
                        raise ValueError("Invalid note for the selected option")


@dataclass(frozen=True, slots=True)
class ElicitationResponse:
    """保存一次交互终态。MCP 表单不进入历史，提问仅回显已提交的公开回答。"""

    action: ElicitationAction
    content: tuple[tuple[str, FormValue], ...] = ()
    notes: tuple[tuple[str, str], ...] = ()
    other_answers: tuple[str, ...] = ()
    on_sent: typing.Callable[[], None] | None = field(default=None, compare=False, repr=False)

    def question_answer(self, question: ElicitationField) -> tuple[str | None, str]:
        """为协议和当前会话的显示提供同一组选项原值与附加文字。"""
        value = dict(self.content).get(question.name)
        if not isinstance(value, str):
            return None, ""
        if question.name in self.other_answers:
            return OTHER_OPTION_LABEL, value.strip()
        if question.choices:
            return value, dict(self.notes).get(question.name, "").strip()
        return None, value.strip()


if __name__ == '__main__':
    pass
