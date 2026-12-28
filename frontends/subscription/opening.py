# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import hashlib
import json
import platform
import socket
import ssl
import typing
import uuid

import httpx

from metadata import const
from observability import (
    observe,
    observe_exception,
)
from protocol.schema.subscription import AgentOpenData
from .client import AgentClient
from .models import AgentConfig


def iter_exception_chain(exc: BaseException) -> typing.Iterator[BaseException]:
    """按因果链展开异常，便于识别被包装过的 TLS 错误。"""
    stack = [exc]

    seen: set[int] = set()

    while stack:
        current = stack.pop()
        marker = id(current)
        if marker in seen:
            continue
        seen.add(marker)
        yield current

        for nested in (getattr(current, "__cause__", None), getattr(current, "__context__", None)):
            if isinstance(nested, BaseException):
                stack.append(nested)


def is_tls_certificate_error(exc: BaseException) -> bool:
    """识别证书校验失败，避免把不可恢复问题当成普通网络抖动重试。"""
    patterns = (
        "certificate verify failed",
        "certificate_verify_failed",
        "self-signed certificate",
        "self signed certificate",
        "unable to get local issuer certificate",
    )

    for current in iter_exception_chain(exc):
        if isinstance(current, ssl.SSLCertVerificationError):
            return True

        message = f"{type(current).__name__}: {current}".lower()
        if isinstance(current, ssl.SSLError) and any(pattern in message for pattern in patterns):
            return True
        if any(pattern in message for pattern in patterns):
            return True

    return False


def summarize_tls_certificate_error(exc: BaseException) -> str:
    """返回证书校验失败链路中最有用的一段摘要。"""
    for current in iter_exception_chain(exc):
        message = f"{type(current).__name__}: {current}".strip()
        lowered = message.lower()
        if (
            isinstance(current, ssl.SSLCertVerificationError)
            or "certificate verify failed" in lowered
            or "certificate_verify_failed" in lowered
            or "self-signed certificate" in lowered
            or "self signed certificate" in lowered
            or "unable to get local issuer certificate" in lowered
        ):
            return message

    return f"{type(exc).__name__}: {exc}"


def build_device_id() -> str:
    """为当前设备生成稳定的订阅设备标识。"""
    raw = "|".join(
        [
            socket.gethostname().strip().lower(),
            hex(uuid.getnode()),
            platform.system().strip().lower(),
            platform.machine().strip().lower()
        ]
    )
    digest = hashlib.sha1(raw.encode(const.CHARSET, errors="ignore")).hexdigest()[:16]
    return f"dev_{digest}"


async def _open_subscription(
    client: AgentClient,
    config: AgentConfig
) -> tuple[AgentOpenData, str]:
    """使用固定 device_id 发起 open；409 冲突时把服务端错误细节打出来。"""
    try:
        opened = await client.open_session(
            device_id=config.device_id,
            agent_id=config.agent_id,
            client_version=config.client_version,
            platform=config.platform,
            arch=config.arch
        )
        return opened, config.device_id
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 409:
            raise
        log_http_error_detail("[Agent] open conflict", exc)
        raise


async def open_runtime(
    client: AgentClient,
    config: AgentConfig
) -> tuple[AgentOpenData, str]:
    """持续重试 open，直到成功创建会话。"""
    while True:
        try:
            return await _open_subscription(client, config)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                observe(
                    "agent.open.retry",
                    level="WARNING",
                    reason="conflict",
                    retry_after_sec=5,
                )
                await asyncio.sleep(5.0)
                continue
            raise
        except (OSError, httpx.HTTPError, asyncio.TimeoutError) as exc:
            if is_tls_certificate_error(exc):
                observe_exception(
                    "agent.open.failed",
                    exc,
                    reason="tls",
                    detail=summarize_tls_certificate_error(exc),
                )
                raise
            observe_exception(
                "agent.open.retry",
                exc,
                level="WARNING",
                retry_after_sec=5,
            )
            await asyncio.sleep(5.0)
            continue


class AgentErrorDetail(typing.TypedDict, total=False):
    """保存订阅 HTTP 边界校验后的错误码与展示消息。"""
    code: str
    message: str


def extract_http_error_detail(exc: httpx.HTTPStatusError) -> AgentErrorDetail:
    """从正式错误信封中提取已校验的订阅错误字段。"""
    try:
        payload = exc.response.json()
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}

    if not isinstance(payload, dict):
        return {}

    details = payload.get("details")
    if not isinstance(details, dict):
        return {}
    result: AgentErrorDetail = {}
    code = details.get("code")
    message = details.get("message")
    if isinstance(code, str):
        result["code"] = code
    if isinstance(message, str):
        result["message"] = message
    return result


def log_http_error_detail(prefix: str, exc: httpx.HTTPStatusError) -> None:
    """记录已校验的订阅错误码与消息。"""
    _ = prefix
    detail = extract_http_error_detail(exc)

    code = detail.get("code")
    message = detail.get("message")

    observe(
        "agent.open.conflict",
        level="WARNING",
        status=exc.response.status_code,
        code=code,
        message=message,
    )


if __name__ == '__main__':
    pass
