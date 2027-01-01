# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import re
import typing
from urllib.parse import (
    urlsplit,
    urlunsplit,
)

from agent.protocol.failures import failure_message

_EXTERNAL_URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_SENSITIVE_PATH_COMPONENT = re.compile(r"^[A-Za-z0-9_-]{24,}$")
_BEARER_PATTERN = re.compile(r"\bBearer\s+[^\s,;]+", re.IGNORECASE)

_ANSI_ESCAPE_PATTERN = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b][^\x07\x1b]*(?:\x07|\x1b\\)"
)

_CREDENTIAL_PATTERN = re.compile(
    r'''(["']?\b(?:authorization|access[_-]?token|api[_-]?key|token|secret|password)\b["']?)'''
    r'''(\s*[:=]\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;&]+)''',
    re.IGNORECASE,
)


def flatten_exceptions(exc: BaseException) -> typing.Iterator[BaseException]:
    """展开异常组，便于按底层异常做判断。"""
    if isinstance(exc, BaseExceptionGroup):
        for item in exc.exceptions:
            yield from flatten_exceptions(item)
        return

    yield exc


def summarize_exception(exc: BaseException) -> str:
    """从异常组中挑一个经过脱敏的展示和日志摘要。"""
    for item in flatten_exceptions(exc):
        text = redact_external_text(failure_message(item, ""))
        if text:
            return text

    return "MCP operation failed."


def redact_external_text(value: str) -> str:
    """在外部传输异常和 stderr 诊断边界隐藏 URL 和凭据值。"""
    text = _ANSI_ESCAPE_PATTERN.sub("", value)
    text = _EXTERNAL_URL_PATTERN.sub(_redact_external_url_match, text)
    text = _BEARER_PATTERN.sub("Bearer <redacted>", text)
    return _CREDENTIAL_PATTERN.sub(
        lambda match: f"{match.group(1)}{match.group(2)}<redacted>",
        text,
    )


def _redact_external_url_match(match: re.Match[str]) -> str:
    """把异常文本中的一个 HTTP URL 转换为可记录形式。"""
    raw = match.group(0)
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return "<redacted-url>"

    path = "/".join(
        "<redacted>" if _SENSITIVE_PATH_COMPONENT.fullmatch(part) else part
        for part in parsed.path.split("/")
    )
    return urlunsplit((
        parsed.scheme,
        parsed.netloc.rsplit("@", 1)[-1],
        path,
        "<redacted>" if parsed.query else "",
        "<redacted>" if parsed.fragment else "",
    ))


if __name__ == '__main__':
    pass
