# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import os
import typing
from pathlib import Path

from agent.ports.process_tools import EXEC_COMMAND_DEFAULT_OUTPUT_CHARS
from infrastructure.platform.encoding import decode_process_output


class WorkspaceContext(object):
    """为工作区命令提供路径约束、输出限制和结果封装。"""

    agent_id: str = "native_coding"

    def __init__(self, root: str | os.PathLike[str] | None = None) -> None:
        """固定工作区根目录和命令输出上限。"""
        self.root = Path(root or os.getcwd()).resolve()
        self.max_output_chars: int = EXEC_COMMAND_DEFAULT_OUTPUT_CHARS

    def relative_path(self, path: Path) -> str:
        """把路径转换为相对工作区的展示路径。"""
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def resolve_path(self, path: str | None = None) -> Path:
        """解析工作区内路径，并拒绝越过工作区边界的路径。"""
        raw = str(path or ".").strip() or "."
        candidate = Path(raw)

        if not candidate.is_absolute():
            candidate = self.root / candidate

        resolved = candidate.resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise ValueError(f"path outside workspace: {raw}")

        return resolved

    def clip_output(self, text: str, *, max_chars: int | None = None) -> str:
        """按字符上限截断输出文本，并附加截断说明。"""
        limit = max_chars or self.max_output_chars
        if len(text) <= limit:
            return text
        return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"

    @staticmethod
    def decode_bytes(data: bytes) -> str:
        """使用候选编码解码字节数据。"""
        return decode_process_output(data)

    @staticmethod
    def local_command_metadata() -> dict[str, str | list[str]]:
        """为单次命令和持续命令的首次结果提供本地执行元数据。"""
        return {
            "risk": "local",
            "category": "command",
            "risk_signals": [],
            "execution_target": "local",
            "project_types": [],
        }

    @staticmethod
    def ok_result(text: str, **data: typing.Any) -> dict[str, typing.Any]:
        """构造统一的成功工具返回结构。"""
        payload = {"ok": True, **data}
        if payload.get("ok") is False:
            WorkspaceContext.enrich_failure_facts(payload)
        ok = bool(payload.pop("ok"))
        return {
            "ok": ok,
            "text": text,
            "attachments": [],
            "data": payload,
            "logs": []
        }

    @staticmethod
    def failure_context(data: dict[str, typing.Any]) -> dict[str, typing.Any]:
        """从失败结果中提取稳定的事实上下文字段。"""
        keys = [
            "cwd",
            "command",
            "resolved_command",
            "tool",
            "error",
            "exception_type",
            "backend_code",
            "evidence_source",
            "evidence_code",
            "stage",
            "retryable",
            "execution_backend",
            "sandbox_mode",
            "exit_code",
            "timed_out",
        ]

        context: dict[str, typing.Any] = {}
        for key in keys:
            if key not in data:
                continue
            value = data.get(key)
            if value is None or value == "":
                continue
            context[key] = value

        return context

    @staticmethod
    def enrich_failure_facts(payload: dict[str, typing.Any]) -> dict[str, typing.Any]:
        """补齐失败结果的 reason 和事实上下文，不生成修复策略。"""
        reason = str(payload.get("reason") or "operation_failed")

        payload["reason"] = reason
        if not isinstance(payload.get("failure_context"), dict):
            payload["failure_context"] = WorkspaceContext.failure_context(payload)

        return payload

    @staticmethod
    def fail_result(reason: str, **data: typing.Any) -> dict[str, typing.Any]:
        """构造统一的失败工具返回结构。"""
        payload = {"ok": False, "reason": reason, **data}
        payload.pop("ok", None)

        WorkspaceContext.enrich_failure_facts(payload)

        return {
            "ok": False,
            "text": f"native coding failed: {reason}",
            "attachments": [],
            "data": payload,
            "logs": []
        }


class WorkspaceComponent(object):
    """共享工作区编码运行时上下文的组件包装器。"""

    def __init__(self, core: WorkspaceContext) -> None:
        """保存共享的工作区上下文。"""
        self.core = core

    @property
    def max_output_chars(self) -> int:
        """返回命令输出的字符上限。"""
        return self.core.max_output_chars

    @staticmethod
    def decode_bytes(data: bytes) -> str:
        """按项目默认字符集解码字节数据。"""
        return WorkspaceContext.decode_bytes(data)

    @staticmethod
    def fail_result(reason: str, **data: typing.Any) -> dict[str, typing.Any]:
        """构造统一失败返回结构。"""
        return WorkspaceContext.fail_result(reason, **data)

    def relative_path(self, path: Path) -> str:
        """委托生成相对工作区路径。"""
        return self.core.relative_path(path)

    def resolve_path(self, path: str | None = None) -> Path:
        """委托解析工作区内路径。"""
        return self.core.resolve_path(path)

    def clip_output(self, text: str, *, max_chars: int | None = None) -> str:
        """委托按字符上限截断文本。"""
        return self.core.clip_output(text, max_chars=max_chars)


if __name__ == '__main__':
    pass
