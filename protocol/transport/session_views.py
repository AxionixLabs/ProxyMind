# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

import httpx

from protocol.transport.auth import build_service_headers
from protocol.transport.endpoints import service_endpoints
from protocol.transport.http_client import open_http_client


async def post_stream_event(
    cid: str,
    sid: str,
    event: dict[str, typing.Any],
    *,
    timeout: float = 30.0
) -> None:
    """提交当前协议的事件，持久化序号由服务端分配。"""
    if event.get("proto") != "runtime.v1":
        raise ValueError("event proto must be runtime.v1")
    headers = build_service_headers()
    payload = {
        "cid": cid,
        "sid": sid,
        "event": event
    }
    async with open_http_client(lambda: httpx.AsyncClient(timeout=timeout)) as client:
        r = await client.post(service_endpoints.endpoint("/v1/events/ingest"), headers=headers, json=payload)
        r.raise_for_status()


async def open_session_view_access(
    cid: str,
    sid: str,
    *,
    proto: typing.Literal["runtime.v1", "batch.v1"] = "batch.v1",
    timeout: float = 10.0
) -> dict[str, typing.Any]:
    """获取服务端会话的只读访问凭据和查看地址。"""
    if proto not in ("runtime.v1", "batch.v1"):
        raise ValueError("invalid session view protocol")
    headers = build_service_headers()
    payload = {"cid": cid, "sid": sid, "proto": proto}

    async with open_http_client(lambda: httpx.AsyncClient(timeout=timeout)) as client:
        r = await client.post(service_endpoints.endpoint("/v1/sessions/view-access"), headers=headers, json=payload)
        r.raise_for_status()
        body = r.json()

    if not isinstance(body, dict):
        raise RuntimeError("sessions/view-access returned non-object payload")
    if body.get("ok") is not True:
        raise RuntimeError("session view access was rejected")

    data = body.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("sessions/view-access missing data object")

    return data


if __name__ == '__main__':
    pass
