# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import re
import typing
from collections.abc import Mapping
from dataclasses import (
    dataclass,
    field,
)

from protocol.schema.json_value import (
    JsonObject,
    JsonValue,
)
ReviewCorrectness: typing.TypeAlias = typing.Literal[
    "correct",
    "incorrect",
    "unknown",
]
_BRANCH_INVALID_CHARS: typing.Final[frozenset[str]] = frozenset("~^:?*[\\")
_SHA_PATTERN = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")


def normalize_review_path(value: str, *, label: str) -> str:
    """规范化并校验 Review 使用的相对路径。"""
    normalized = value.replace("\\", "/").strip()
    parts = normalized.split("/")
    if (
        not normalized
        or len(normalized) > 1024
        or normalized.startswith("/")
        or (len(normalized) >= 2 and normalized[1] == ":")
        or any(part in {"", ".", ".."} for part in parts)
        or any(ord(char) < 32 or ord(char) == 127 for char in normalized)
    ):
        raise ValueError(f"{label} must be a normalized relative path")
    return normalized


def _mapping(value: JsonValue, label: str) -> dict[str, JsonValue]:
    """读取 JSON 对象并复制为可校验字典。"""
    if not isinstance(value, dict):
        raise TypeError(f"{label} must be an object")
    return dict(value)


def _exact_fields(
    payload: Mapping[str, JsonValue],
    expected: frozenset[str],
    label: str,
) -> None:
    """拒绝协议对象缺失字段和未声明字段。"""
    missing = sorted(expected.difference(payload))
    if missing:
        raise ValueError(f"{label} is missing fields: {', '.join(missing)}")
    unknown = sorted(set(payload).difference(expected))
    if unknown:
        raise ValueError(f"{label} contains unknown fields: {', '.join(unknown)}")


def _declared_fields(
    payload: Mapping[str, JsonValue],
    *,
    required: frozenset[str],
    allowed: frozenset[str],
    label: str,
) -> None:
    """校验必填字段，同时允许正式声明的默认字段省略。"""
    missing = sorted(required.difference(payload))
    if missing:
        raise ValueError(f"{label} is missing fields: {', '.join(missing)}")
    unknown = sorted(set(payload).difference(allowed))
    if unknown:
        raise ValueError(f"{label} contains unknown fields: {', '.join(unknown)}")


def _required_text(
    value: JsonValue,
    label: str,
    *,
    max_length: int,
) -> str:
    """读取有长度上限的非空文本。"""
    if not isinstance(value, str):
        raise TypeError(f"{label} must be text")
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{label} is required")
    if len(normalized) > max_length:
        raise ValueError(f"{label} exceeds the length limit")
    return normalized


def _strict_int(value: JsonValue, label: str) -> int:
    """读取不接受布尔值的整数。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    return value


def _strict_score(value: JsonValue, label: str) -> float:
    """读取零到一之间的严格数值。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be a number")
    score = float(value)
    if score < 0.0 or score > 1.0:
        raise ValueError(f"{label} must be between zero and one")
    return score


def _normalize_branch(value: str) -> str:
    """按服务端契约规范化并校验 Git branch ref。"""
    normalized = value.strip()
    segments = normalized.split("/")
    if (
        not normalized
        or len(normalized) > 255
        or normalized in {"@", "."}
        or normalized.startswith(("-", "/"))
        or normalized.endswith(("/", "."))
        or "//" in normalized
        or ".." in normalized
        or "@{" in normalized
        or any(ord(char) < 33 or ord(char) == 127 for char in normalized)
        or any(char in _BRANCH_INVALID_CHARS for char in normalized)
        or any(segment.startswith(".") or segment.endswith(".lock") for segment in segments)
    ):
        raise ValueError("branch is invalid")
    return normalized


@dataclass(frozen=True, slots=True)
class ReviewUncommittedTarget:
    """声明审查工作区中的未提交改动。"""

    type: typing.Literal["uncommitted_changes"] = field(
        default="uncommitted_changes",
        init=False,
    )

    def request_payload(self) -> JsonObject:
        """返回未提交改动目标的 wire 对象。"""
        return {"type": self.type}


@dataclass(frozen=True, slots=True)
class ReviewBaseBranchTarget:
    """声明以指定基础分支为审查基线。"""

    branch: str
    merge_base_sha: str | None = None
    type: typing.Literal["base_branch"] = field(
        default="base_branch",
        init=False,
    )

    def __post_init__(self) -> None:
        """规范化基础分支名称和客户端冻结的 merge base。"""
        object.__setattr__(self, "branch", _normalize_branch(self.branch))
        merge_base_sha = self.merge_base_sha
        if merge_base_sha is not None:
            if not isinstance(merge_base_sha, str):
                raise TypeError("review merge base sha must be text or null")
            normalized_sha = merge_base_sha.strip().lower()
            if _SHA_PATTERN.fullmatch(normalized_sha) is None:
                raise ValueError("review merge base sha is invalid")
            object.__setattr__(self, "merge_base_sha", normalized_sha)

    def request_payload(self) -> JsonObject:
        """返回基础分支目标的 wire 对象。"""
        return {
            "type": self.type,
            "branch": self.branch,
            "merge_base_sha": self.merge_base_sha,
        }


@dataclass(frozen=True, slots=True)
class ReviewCommitTarget:
    """声明需要审查的不可变提交。"""

    sha: str
    title: str | None = None
    type: typing.Literal["commit"] = field(default="commit", init=False)

    def __post_init__(self) -> None:
        """规范化提交摘要和可选标题。"""
        normalized_sha = self.sha.strip().lower()
        if _SHA_PATTERN.fullmatch(normalized_sha) is None:
            raise ValueError("review commit sha is invalid")
        normalized_title = self.title.strip() if self.title is not None else None
        if normalized_title == "":
            normalized_title = None
        if normalized_title is not None and len(normalized_title) > 500:
            raise ValueError("review commit title exceeds the length limit")
        object.__setattr__(self, "sha", normalized_sha)
        object.__setattr__(self, "title", normalized_title)

    def request_payload(self) -> JsonObject:
        """返回提交目标的 wire 对象。"""
        return {"type": self.type, "sha": self.sha, "title": self.title}


@dataclass(frozen=True, slots=True)
class ReviewCustomTarget:
    """声明结构化自定义审查指令。"""

    instructions: str
    type: typing.Literal["custom"] = field(default="custom", init=False)

    def __post_init__(self) -> None:
        """去除指令首尾空白并拒绝空指令。"""
        normalized = self.instructions.strip()
        if not normalized:
            raise ValueError("review instructions are required")
        if len(normalized) > 20_000:
            raise ValueError("review instructions exceed the length limit")
        object.__setattr__(self, "instructions", normalized)

    def request_payload(self) -> JsonObject:
        """返回自定义目标的 wire 对象。"""
        return {"type": self.type, "instructions": self.instructions}


ReviewTarget: typing.TypeAlias = (
    ReviewUncommittedTarget
    | ReviewBaseBranchTarget
    | ReviewCommitTarget
    | ReviewCustomTarget
)


def parse_review_target(value: JsonValue) -> ReviewTarget:
    """严格解析 Review target 判别联合。"""
    payload = _mapping(value, "review target")
    target_type = payload.get("type")
    if target_type == "uncommitted_changes":
        _exact_fields(payload, frozenset({"type"}), "review target")
        return ReviewUncommittedTarget()
    if target_type == "base_branch":
        _exact_fields(
            payload,
            frozenset({"type", "branch", "merge_base_sha"}),
            "review target",
        )
        branch = payload["branch"]
        merge_base_sha = payload["merge_base_sha"]
        if not isinstance(branch, str):
            raise TypeError("review target branch must be text")
        if merge_base_sha is not None and not isinstance(merge_base_sha, str):
            raise TypeError("review target merge_base_sha must be text or null")
        return ReviewBaseBranchTarget(
            branch=branch,
            merge_base_sha=merge_base_sha,
        )
    if target_type == "commit":
        _declared_fields(
            payload,
            required=frozenset({"type", "sha"}),
            allowed=frozenset({"type", "sha", "title"}),
            label="review target",
        )
        sha = payload["sha"]
        title = payload.get("title")
        if not isinstance(sha, str):
            raise TypeError("review target sha must be text")
        if title is not None and not isinstance(title, str):
            raise TypeError("review target title must be text or null")
        return ReviewCommitTarget(sha=sha, title=title)
    if target_type == "custom":
        _exact_fields(
            payload,
            frozenset({"type", "instructions"}),
            "review target",
        )
        instructions = payload["instructions"]
        if not isinstance(instructions, str):
            raise TypeError("review target instructions must be text")
        return ReviewCustomTarget(instructions=instructions)
    raise ValueError("review target type is invalid")


@dataclass(frozen=True, slots=True)
class ReviewLineRange:
    """描述审查发现对应的闭区间行号。"""

    start: int
    end: int

    def __post_init__(self) -> None:
        """校验起止行号。"""
        if (
            isinstance(self.start, bool)
            or isinstance(self.end, bool)
            or not isinstance(self.start, int)
            or not isinstance(self.end, int)
            or self.start < 1
            or self.end < self.start
        ):
            raise ValueError("review line range is invalid")

    def payload(self) -> JsonObject:
        """返回行号范围的协议对象。"""
        return {"start": self.start, "end": self.end}


@dataclass(frozen=True, slots=True)
class ReviewCodeLocation:
    """描述审查发现对应的受信代码位置。"""

    path: str
    line_range: ReviewLineRange

    def __post_init__(self) -> None:
        """规范化代码位置路径。"""
        object.__setattr__(
            self,
            "path",
            normalize_review_path(self.path, label="review code location"),
        )

    def payload(self) -> JsonObject:
        """返回代码位置的协议对象。"""
        return {"path": self.path, "line_range": self.line_range.payload()}


@dataclass(frozen=True, slots=True)
class ReviewFinding:
    """描述单条可定位的代码审查发现。"""

    title: str
    body: str
    confidence_score: float
    priority: int
    code_location: ReviewCodeLocation

    def __post_init__(self) -> None:
        """校验发现文本、置信度和优先级。"""
        normalized_title = self.title.strip()
        normalized_body = self.body.strip()
        if not normalized_title or len(normalized_title) > 500:
            raise ValueError("review finding title is invalid")
        if not normalized_body or len(normalized_body) > 20_000:
            raise ValueError("review finding body is invalid")
        if (
            isinstance(self.confidence_score, bool)
            or not isinstance(self.confidence_score, (int, float))
            or not 0.0 <= self.confidence_score <= 1.0
        ):
            raise ValueError("review finding confidence score is invalid")
        if (
            isinstance(self.priority, bool)
            or not isinstance(self.priority, int)
            or not 0 <= self.priority <= 3
        ):
            raise ValueError("review finding priority is invalid")
        object.__setattr__(self, "title", normalized_title)
        object.__setattr__(self, "body", normalized_body)
        object.__setattr__(self, "confidence_score", float(self.confidence_score))

    def payload(self) -> JsonObject:
        """返回审查发现的协议对象。"""
        return {
            "title": self.title,
            "body": self.body,
            "confidence_score": self.confidence_score,
            "priority": self.priority,
            "code_location": self.code_location.payload(),
        }


@dataclass(frozen=True, slots=True)
class ReviewOutput:
    """描述 Review Turn 的唯一结构化结果。"""

    findings: tuple[ReviewFinding, ...]
    overall_correctness: ReviewCorrectness
    overall_explanation: str
    overall_confidence_score: float

    def __post_init__(self) -> None:
        """校验总体说明、置信度和发现数量。"""
        explanation = self.overall_explanation.strip()
        if not explanation or len(explanation) > 50_000:
            raise ValueError("review overall explanation is invalid")
        if self.overall_correctness not in {"correct", "incorrect", "unknown"}:
            raise ValueError("review overall correctness is invalid")
        if (
            isinstance(self.overall_confidence_score, bool)
            or not isinstance(self.overall_confidence_score, (int, float))
            or not 0.0 <= self.overall_confidence_score <= 1.0
        ):
            raise ValueError("review overall confidence score is invalid")
        if len(self.findings) > 200:
            raise ValueError("review output contains too many findings")
        object.__setattr__(self, "overall_explanation", explanation)
        object.__setattr__(
            self,
            "overall_confidence_score",
            float(self.overall_confidence_score),
        )

    def payload(self) -> JsonObject:
        """返回 Review 结果的协议对象。"""
        return {
            "findings": [item.payload() for item in self.findings],
            "overall_correctness": self.overall_correctness,
            "overall_explanation": self.overall_explanation,
            "overall_confidence_score": self.overall_confidence_score,
        }


def _parse_review_location(value: JsonValue) -> ReviewCodeLocation:
    """严格解析审查代码位置。"""
    payload = _mapping(value, "review code location")
    _exact_fields(
        payload,
        frozenset({"path", "line_range"}),
        "review code location",
    )
    path = payload["path"]
    if not isinstance(path, str):
        raise TypeError("review code location path must be text")
    raw_range = _mapping(payload["line_range"], "review line range")
    _exact_fields(
        raw_range,
        frozenset({"start", "end"}),
        "review line range",
    )
    return ReviewCodeLocation(
        path=path,
        line_range=ReviewLineRange(
            start=_strict_int(raw_range["start"], "review line range start"),
            end=_strict_int(raw_range["end"], "review line range end"),
        ),
    )


def _parse_review_finding(value: JsonValue) -> ReviewFinding:
    """严格解析单条 Review finding。"""
    payload = _mapping(value, "review finding")
    _exact_fields(
        payload,
        frozenset({
            "title",
            "body",
            "confidence_score",
            "priority",
            "code_location",
        }),
        "review finding",
    )
    return ReviewFinding(
        title=_required_text(payload["title"], "review finding title", max_length=500),
        body=_required_text(payload["body"], "review finding body", max_length=20_000),
        confidence_score=_strict_score(
            payload["confidence_score"],
            "review finding confidence_score",
        ),
        priority=_strict_int(payload["priority"], "review finding priority"),
        code_location=_parse_review_location(payload["code_location"]),
    )


def parse_review_output(value: JsonValue) -> ReviewOutput:
    """严格解析 ReviewOutput，拒绝未知字段。"""
    payload = _mapping(value, "review output")
    _declared_fields(
        payload,
        required=frozenset({
            "overall_correctness",
            "overall_explanation",
            "overall_confidence_score",
        }),
        allowed=frozenset({
            "findings",
            "overall_correctness",
            "overall_explanation",
            "overall_confidence_score",
        }),
        label="review output",
    )
    raw_findings = payload.get("findings", [])
    if not isinstance(raw_findings, list):
        raise TypeError("review findings must be a list")
    correctness = payload["overall_correctness"]
    if correctness not in {"correct", "incorrect", "unknown"}:
        raise ValueError("review overall correctness is invalid")
    return ReviewOutput(
        findings=tuple(_parse_review_finding(item) for item in raw_findings),
        overall_correctness=correctness,
        overall_explanation=_required_text(
            payload["overall_explanation"],
            "review overall explanation",
            max_length=50_000,
        ),
        overall_confidence_score=_strict_score(
            payload["overall_confidence_score"],
            "review overall confidence_score",
        ),
    )


if __name__ == '__main__':
    pass
