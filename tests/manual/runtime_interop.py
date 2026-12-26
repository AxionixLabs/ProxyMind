# -*- coding: utf-8 -*-
"""由服务端隔离测试进程启动，验证同版本 SDK 的真实回环传输。"""

import asyncio
import base64
import json
import os
import uuid
from contextlib import AsyncExitStack
from unittest.mock import Mock
from contextlib import aclosing
from urllib.parse import urlsplit

import httpx
from websockets.exceptions import InvalidStatus

from frontends.subscription.client import AgentClient
from agent.ports import SubscriptionHost
from frontends.subscription.forwarding import (
    AgentInbox,
    InboxForwardHandler,
    normalize_forward_request,
)
from frontends.subscription.models import (
    AgentLiveStatus,
    AgentSessionRuntime,
)
from frontends.subscription.ws import (
    handle_server_message,
    update_last_acked_seq,
)
from protocol.client.chat import (
    observe_turn,
    stream_chat,
)
from protocol.client.realtime import open_realtime
from protocol.client.session_replay import recover_session_context
from protocol.client.turn_control import (
    get_turn_status,
    interrupt_turn,
)
from protocol.schema.realtime import (
    InputAck,
    MediaClosed,
    MediaTicket,
    ResponseAudio,
    ResponseText,
)
from protocol.transport.auth import build_service_headers
from protocol.transport.endpoints import service_endpoints
from protocol.transport.session_views import post_stream_event


async def check_turn() -> None:
    """中止首次读取，跨 HTTP 重启续传，再用同一会话创建新轮次。"""
    tag = uuid.uuid4().hex
    meta = {"cid": f"cid_{tag[:8]}_{tag[8:16]}", "sid": f"sid_{tag[:8]}_abc_{tag[16:22]}"}
    identity = {**meta, "turn_id": "turn_" + tag}
    config = {"primary": {"provider": "openai", "model": "e2e-model", "apikey": "e2e-key"}}
    stream = stream_chat(config, "hold", [], session_mode="create", metadata=meta, turn_id=identity["turn_id"])
    seq: list[int] = []
    async with aclosing(stream):
        async for event in stream:
            assert event.proto == "runtime.v1"
            if event.event_seq:
                seq.append(event.event_seq)
            if event.type == "text.delta":
                break
    assert seq and (await get_turn_status(**identity)).status == "running"
    await post_stream_event(meta["cid"], meta["sid"], {
        **identity, "type": "turn.retrying", "proto": "runtime.v1", "presentation_epoch": 1,
        "round": 1, "attempt": 2, "max_attempts": 6, "retry_in_ms": 5000,
        "reason": "connection_failed", "error_type": "connection_failed",
        "error": {"type": "connection_failed", "source": "provider", "retryable": True, "retry_kind": "connection"},
    })
    print(json.dumps({"step": "restart"}), flush=True)
    assert json.loads(input()) == {"online": True}
    assert (await get_turn_status(**identity)).status == "running"
    await interrupt_turn(**identity)
    resumed = [item async for item in observe_turn(**identity, initial_event_seq=seq[-1])]
    seq.extend(item.event_seq for item in resumed if item.event_seq)
    assert seq == list(range(1, max(seq) + 1))
    assert all(item.proto == "runtime.v1" for item in resumed)
    assert [item.type for item in resumed].count("turn.retrying") == 1
    assert resumed[-1].type == "turn.completed" and resumed[-1].status == "interrupted"
    await recover_session_context(**meta)
    identity["turn_id"] = "turn_" + uuid.uuid4().hex
    followup = stream_chat(config, "hello", [], session_mode="existing", metadata=meta,
                           turn_id=identity["turn_id"], initial_event_seq=max(seq))
    events = [event async for event in followup]
    assert events[-1].type == "turn.completed" and events[-1].status == "completed"
    assert (await get_turn_status(**identity)).status == "completed"


async def check_media(session_id: str) -> None:
    """通过临时授权发送 JPEG、PCM 并验证回执、下行、打断和票据单次使用。"""
    print(json.dumps({"step": "ticket", "session_id": session_id}), flush=True)
    envelope = json.loads(input())
    grant = MediaTicket.model_validate(envelope["response"])
    assert grant.capabilities.session_id == session_id
    async with open_realtime(grant) as media:
        assert await media.send_video(base64.b64decode(envelope["image"], validate=True)) == 1
        ack = await media.receive()
        assert isinstance(ack, InputAck) and ack.channel == "video" and ack.status == "accepted"
        assert await media.send_audio(bytes(4800), final=True) == 1
        replies = [await media.receive() for _ in range(5)]
        assert any(isinstance(item, ResponseAudio) and item.pcm == bytes(2) for item in replies)
        assert any(isinstance(item, ResponseText) and item.text == "ok" for item in replies)
        assert any(isinstance(item, ResponseAudio) and item.final for item in replies)
        assert any(isinstance(item, ResponseText) and item.final for item in replies)
        await media.interrupt()
        ack = await media.receive()
        assert isinstance(ack, InputAck) and ack.status == "interrupted"
        await media.finish()
        closed = await media.receive()
        assert isinstance(closed, MediaClosed) and closed.video_received == 1 and closed.reason == "client_closed"
    try:
        async with open_realtime(grant):
            raise AssertionError("media ticket was reusable")
    except InvalidStatus as exc:
        assert exc.response.status_code == 401


async def check_subscription(origin: str) -> None:
    """用设备凭据创建网页会话，并从独立订阅连接确认任务与恢复身份。"""
    api = AgentClient(base_url=origin)
    device = "test_" + uuid.uuid4().hex[:10]
    opened = await api.open_session(device_id=device, agent_id="test_agent", client_version="1.0",
                                    platform="windows", arch="x64")
    sid, token, url = opened.session.session_id, opened.ws_token, opened.ws_url
    assert opened.web_url == origin + "/chat" and url.endswith("/v1/agents/ws")
    assert opened.credential.scopes == ["agent.invoke"]
    ws = await api.connect_ws(session_id=sid, ws_token=token, ws_base_url=url)
    async with AsyncExitStack() as sockets:
        await sockets.enter_async_context(ws)
        ready = await api.recv_json(ws)
        assert ready["type"] == "ready" and ready["seq"] is None
        await api.send_hello(ws, session_id=sid, device_id=device, client_version="1.0")
        assert (await api.recv_json(ws))["type"] == "ack"
        await api.send_runtime_bind(
            ws, session_id=sid,
            llm_conf={"primary": {"provider": "openai", "model": "e2e-model", "apikey": "e2e-key"}},
        )
        bound = await api.recv_json(ws)
        assert bound["type"] == "ack" and bound["payload"]["status"] == "runtime.bound" and bound["seq"] is None
        await check_media(sid)
        async with httpx.AsyncClient(base_url=origin, trust_env=False, headers={"Origin": origin}) as web:
            login = await web.post("/v1/web/session", json={"api_key": opened.credential.token})
            login.raise_for_status()
            web.headers["X-CSRF-Token"] = login.json()["csrf_token"]
            cid = str(uuid.uuid4())
            (await web.post("/v1/conversations", json={"conversation_id": cid})).raise_for_status()
            body = {"conversation_id": cid, "request_id": str(uuid.uuid4()), "message": "Check"}
            sent = await web.post("/v1/messages", json=body)
            sent.raise_for_status()
            msg = await asyncio.wait_for(api.recv_json(ws), 5)
            assert msg["type"] == "task.dispatch" and msg["seq"] == 1
            await ws.close()
            recovered = await api.resume_session(session_id=sid, resume_token=opened.resume_token, last_acked_seq=0)
            assert recovered.resumable and recovered.next_seq == 2
            ws = await api.connect_ws(session_id=sid, ws_token=recovered.ws_token, ws_base_url=recovered.ws_url)
            await sockets.enter_async_context(ws)
            runtime = AgentSessionRuntime(
                session_id=sid, ws_token=None, resume_token=recovered.resume_token,
                credential=recovered.credential.token, web_url=recovered.web_url, ws_url=recovered.ws_url,
                device_id=device, client_version="1.0", resume_pending=True,
            )
            host = Mock(spec=SubscriptionHost)
            inbox, status = AgentInbox(), AgentLiveStatus()
            handler = InboxForwardHandler(inbox, disposition_resolver=lambda: "auto_run")
            ready = await api.recv_json(ws)
            assert ready["type"] == "ready"
            await handle_server_message(host, api, ws, runtime, ready, status, handler)
            await api.send_hello(ws, session_id=sid, device_id=device, client_version="1.0")
            assert (await api.recv_json(ws))["type"] == "ack"
            await api.send_resume(ws, session_id=sid, last_acked_seq=0)
            result = await api.recv_json(ws)
            assert result["type"] == "resume.result" and result["payload"]["resumable"] is True
            await handle_server_message(host, api, ws, runtime, result, status, handler)
            replay = await api.recv_json(ws)
            assert replay["type"] == "replay.batch" and replay["seq"] is None
            assert replay["payload"] == {"from_seq": 1, "to_seq": 1, "messages": [msg]}
            payload = msg["payload"]
            assert normalize_forward_request(payload) == "Check"
            assert payload["call_id"] == sent.json()["call_id"]
            target = dict(session_id=sid, cid=msg["cid"], sid=msg["sid"], call_id=payload["call_id"])
            cursor = await handle_server_message(host, api, ws, runtime, replay, status, handler)
            update_last_acked_seq(runtime, cursor)
            assert runtime.last_acked_seq == 1 and not runtime.resume_pending
            assert [item.request.message_id for item in inbox.pending_items()] == [msg["message_id"]]
            assert (await api.recv_json(ws))["type"] == "ack"
            for step in (api.send_task_started, api.send_task_completed):
                await step(ws, **target)
                assert (await api.recv_json(ws))["type"] == "ack"
            again = await web.post("/v1/messages", json=body)
            again.raise_for_status()
            assert again.json()["call_id"] == target["call_id"]
    resumed = await api.resume_session(
        session_id=sid, resume_token=recovered.resume_token, last_acked_seq=runtime.last_acked_seq,
    )
    assert resumed.session_id == sid and resumed.resumable
    assert resumed.credential.public_id == opened.credential.public_id
    ws = await api.connect_ws(session_id=sid, ws_token=resumed.ws_token, ws_base_url=resumed.ws_url)
    async with ws:
        assert (await api.recv_json(ws))["type"] == "ready"
        await api.send_hello(ws, session_id=sid, device_id=device, client_version="1.0")
        assert (await api.recv_json(ws))["type"] == "ack"
        await api.send_resume(ws, session_id=sid, last_acked_seq=runtime.last_acked_seq)
        result = await api.recv_json(ws)
        assert result["type"] == "resume.result" and result["payload"]["next_seq"] == 2
        replay = await api.recv_json(ws)
        assert replay["type"] == "replay.batch"
        assert replay["payload"] == {"from_seq": 2, "to_seq": 2, "messages": []}


async def main() -> None:
    """只向测试进程明确配置的本机隔离端口发送请求。"""
    origin = os.environ["RUNTIME_SERVICE_DOMAIN"]
    url = urlsplit(origin)
    if not __debug__ or not url.port or origin != f"http://127.0.0.1:{url.port}":
        raise RuntimeError("an isolated loopback service and enabled assertions are required")
    service_endpoints.configure(origin)
    async with asyncio.timeout(120):
        async with httpx.AsyncClient(base_url=origin, trust_env=False, headers=build_service_headers()) as api:
            for retired in ("/mind", "/mind-chat", "/agents/open", "/mind-replay", "/session/delete", "/turn/status",
                            "/agents/realtime/sessions"):
                assert (await api.post(retired, json={})).status_code == 404
        await check_turn()
        await check_subscription(origin)
    print(json.dumps({"step": "complete"}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
