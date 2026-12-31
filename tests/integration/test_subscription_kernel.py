# -*- coding: utf-8 -*-
"""仅在指定隔离回环服务时执行。模拟原生协议通知，使用实际订阅、轮次和回执适配器。"""

import asyncio
import json
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)
from urllib.parse import urlsplit

import httpx
import pytest

from agent.adapters.protocol.native import (
    NativeKernel,
    NativeOutput,
)
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_sessions import NativeSessions
from agent.application import TurnApplication
from agent.application.approvals.factory import build_approval_request
from agent.application.approvals.models import (
    ApprovalOutcome,
    ResolvedApproval,
)
from agent.harness.process_lifecycle import ProcessLifecycle
from agent.harness.sessions.owner import SessionRuntimeOwner
from agent.ports.content import ResponseIdentity
from frontends.subscription.runtime import (
    AgentRuntime,
    build_default_agent_config,
)
from protocol.eidos.client import TurnSubmission
from protocol.schema import eidos


class LocalProtocol:
    """模拟 Eidos 的 RPC 和通知边界，不执行用户指令，不接触模型。"""

    def __init__(self, tmp_path):
        runtime = NativeRuntime(Path(sys.executable), tmp_path)
        self.sessions = NativeSessions(runtime, Mock(), lambda: str(tmp_path), Mock(), Mock())
        self.kernel = NativeKernel(runtime, Mock(), sessions=self.sessions)
        self.client = AsyncMock()
        self.client.receipts = Mock()
        self.client.unregister_turn_notifications = Mock()
        self.snapshot = SimpleNamespace(current=None, resolved=(), revision=1)
        self.resolved = asyncio.Event()
        self.release = asyncio.Event()
        self.approvals = SimpleNamespace(snapshot=self.snapshot, resolve=self.resolve)

    async def resolve(self, key, decision, *, source):
        request = self.snapshot.current
        assert request.key.request_id == key and decision == "decline"
        outcome = ApprovalOutcome.create(decision, source=source, reason="user")
        self.snapshot.resolved = (ResolvedApproval(request, outcome),)
        self.snapshot.current = None
        self.snapshot.revision += 1
        self.resolved.set()
        return True

    async def run(self, host, *, message, metadata, turn_id, on_turn_progress, on_turn_input_event, **_):
        ctx = SimpleNamespace(cid=metadata["cid"], sid=metadata["sid"], turn_id=turn_id, session_state=Mock())
        execution = SimpleNamespace(context=ctx, message=message, input_payload={}, goal=None)
        output = SimpleNamespace(content=AsyncMock(), presentation=AsyncMock())
        sink = NativeOutput(
            output, Mock(), ResponseIdentity(turn_id, 1, 1, 1), {}, {}, AsyncMock(), set(),
            input_event=on_turn_input_event, on_progress=on_turn_progress,
        )
        physical = "native-" + turn_id
        self.client.submit_once.return_value = TurnSubmission(physical, True)
        self.client.request.return_value = eidos.TurnSteerResponse(turn_id=physical)
        reply = "本机回答 " + message

        async def events(turn):
            assert turn == physical
            if not sink.buffered:
                return SimpleNamespace(payload=eidos.AgentMessageDeltaNotification(
                    thread_id=ctx.sid, turn_id=turn, item_id="m", delta=reply,
                ))
            if message == "input":
                while not self.client.request.await_count:
                    await asyncio.sleep(0.02)
                args = self.client.request.await_args
                assert args.args[0] == "turn/steer"
                value = args.args[1]
                assert value["expectedTurnId"] == turn and value["input"][0]["text"] == "补充任务"
                sink.active_input.observe(eidos.ThreadItem.model_validate({
                    "type": "userMessage", "id": "next", "content": [],
                    "clientId": value["clientUserMessageId"],
                }))
            elif message == "approval":
                self.snapshot.current = build_approval_request({
                    "sid": ctx.sid, "turn_id": turn_id, "tool": "exec_command", "kind": "command",
                    "request_id": "approval-current", "call_id": "command",
                    "available_decisions": ["accept", "decline"],
                })
                await self.resolved.wait()
            elif message == "tool":
                item = {"id": "cmd", "type": "commandExecution", "command": "echo private",
                        "cwd": str(Path.cwd()), "commandActions": [], "status": "completed"}
                await sink.project_item(eidos.ThreadItem.model_validate(item), completed=True)
            elif message == "cancel":
                while not self.client.turn_interrupt.await_count:
                    await asyncio.sleep(0.02)
                self.client.turn_interrupt.assert_awaited_once_with(ctx.sid, turn)
            elif message == "reconnect":
                await self.release.wait()
            return SimpleNamespace(payload=eidos.TurnCompletedNotification.model_validate({
                "threadId": ctx.sid, "turn": {
                    "id": turn, "status": "interrupted" if message == "cancel" else "completed",
                    "items": [{"type": "agentMessage", "id": "m", "text": reply}],
                },
            }))

        self.client.next_turn_notification.side_effect = events
        return await self.kernel._submit(self.client, ctx.sid, execution, sink)


async def _wait_for(http, path, check):
    async with asyncio.timeout(15):
        while True:
            reply = (await http.get(path)).raise_for_status().json()
            if check(reply):
                return reply
            await asyncio.sleep(0.05)


async def _control(runtime, adapter, http, path, message):
    if message not in {"cancel", "input", "approval", "reconnect"}:
        return
    await _wait_for(http, path, lambda data: data["status"] == "running")
    if message == "reconnect":
        await next(iter(runtime.contexts.values())).connection.close()
        adapter.release.set()
        return
    body = {"request_id": str(uuid.uuid4())}
    if message == "input":
        body["message"] = "补充任务"
        endpoint = "inputs"
    elif message == "approval":
        await _wait_for(http, path, lambda data: data["interaction"]["approval"])
        body.update(approval_id="approval-current", decision="decline")
        endpoint = "approvals"
    else:
        endpoint = "cancel"
    assert (await http.post(f"{path}/{endpoint}", json=body)).status_code == 202


@pytest.mark.anyio
@pytest.mark.skipif(os.getenv("PIKA_TEST_SUBSCRIPTION") != "1", reason="requires isolated loopback subscription service")
async def test_subscription_with_local_kernel_and_remote_receipts(tmp_path):
    cfg = build_default_agent_config()
    assert urlsplit(cfg.base_url).hostname in {"127.0.0.1", "::1"}
    cfg.device_id = "test-" + uuid.uuid4().hex[:16]
    host = SimpleNamespace(lifecycle=ProcessLifecycle(), conversation=SimpleNamespace(bind=AsyncMock()))
    adapter = LocalProtocol(tmp_path)
    runtime = AgentRuntime(
        host, approvals=adapter.approvals, protocol_client=adapter.sessions, config=cfg, turn_runner=adapter.run,
        turn_application_factory=lambda path: TurnApplication(runtime_factory=SessionRuntimeOwner),
        environment_snapshot_provider=lambda host: {},
    )
    runtime.bind_receipt_disposition(lambda: "auto_run")
    runtime.start_background()
    try:
        await runtime.wait_until_ready(timeout_sec=8)
        async with httpx.AsyncClient(base_url=cfg.base_url, timeout=15, trust_env=False) as http:
            root = {"Authorization": "Bearer " + runtime.supervisor.runtime.credential}
            response = await http.post("/v1/agent/keys", headers=root, json={
                "caller_tag": "integration", "expire_sec": 300,
                "scopes": ["tasks.read", "tasks.submit", "tasks.cancel", "tasks.input", "tasks.approve"],
            })
            key = response.raise_for_status().json()
            http.headers["Authorization"] = "Bearer " + key["token"]
            conversation = {}
            messages = ("initial", "second", "input", "approval", "tool", "cancel", "reconnect")
            for message in messages:
                body = {"message": message, "request_id": str(uuid.uuid4()), **conversation}
                task = (await http.post("/v1/tasks", json=body)).raise_for_status().json()
                assert (await http.post("/v1/tasks", json=body)).json()["task_id"] == task["task_id"]
                conversation = {"conversation_id": task["conversation_id"]}
                path = "/v1/tasks/" + task["task_id"]
                async with asyncio.timeout(8):
                    while not runtime.inbox.pending_count():
                        await asyncio.sleep(0.02)
                async with asyncio.timeout(20), asyncio.TaskGroup() as group:
                    group.create_task(runtime.run_next())
                    group.create_task(_control(runtime, adapter, http, path, message))
                info = await _wait_for(http, path, lambda data: data["settled"])
                if message == "cancel":
                    assert info["status"] == "cancelled"
                else:
                    assert info["status"] == "completed" and info["result"] == "本机回答 " + message
                stream = (await http.get(path + "/events")).raise_for_status()
                events = [json.loads(line[5:])["type"] for line in stream.text.splitlines() if line.startswith("data:")]
                assert events[0] == "turn.started" and events[-1] == "turn.completed"
                if message == "input":
                    assert info["inputs"][0]["status"] == "committed" and "turn.input.accepted" in events
                elif message == "approval":
                    assert len(info["approvals"]) == 1
                elif message == "tool":
                    assert "tool.call" in events and "tool.output" in events and "echo private" not in stream.text
                assert not runtime.inbox.pending_count()
            assert adapter.client.submit_once.await_count == len(messages)
            assert host.conversation.bind.await_count == len(messages) - 1
            async with asyncio.timeout(5):
                while runtime.status_outbox.pending:
                    await asyncio.sleep(0.02)
            (await http.delete("/v1/agent/keys/" + key["key_id"], headers=root)).raise_for_status()
    finally:
        await runtime.shutdown()
