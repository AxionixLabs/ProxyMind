# -*- coding: utf-8 -*-

import asyncio
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock

import pytest

import agent.harness.execution.root_runner as root_runner_module
import frontends.subscription.forwarding as forwarding_module
from agent.harness.sessions.conversation import ConversationState
from agent.application.turns.context import TurnContext
from protocol.schema.identifiers import (
    new_cid,
    new_sid,
)
from tests.composition.test_controller_runtime_cleanup import _root_session
from frontends.subscription.forwarding import (
    AgentExecutor,
    AgentInbox,
    InboxForwardHandler,
    normalize_forward_request,
)
from frontends.subscription.models import (
    AgentForwardRequest,
    AgentLiveStatus,
    AgentSessionRuntime,
)
from frontends.subscription.status import AgentStatusOutbox
from frontends.subscription.ws import (
    AgentWsProtocolError,
    connect_once,
    handle_server_message,
    parse_forward_request,
    recv_json_or_stop,
)
from agent.application import TurnApplication
from agent.harness.sessions.owner import SessionRuntimeOwner
from agent.harness.process_lifecycle import ProcessLifecycle
from frontends.subscription.client import AgentClient
from agent.application.turns.run_result import RunResult


@pytest.fixture(autouse=True)
def frozen_environment_snapshot(monkeypatch) -> dict[str, object]:
    """固定订阅命令提交时捕获的环境事实。"""
    snapshot = {"snapshot_id": "envsnap_subscription"}
    monkeypatch.setattr(
        forwarding_module,
        "capture_active_turn_environment",
        Mock(return_value=snapshot),
    )
    return snapshot


def _turn_application() -> TurnApplication:
    """创建测试使用的显式 Session runtime。"""
    return TurnApplication(runtime_factory=SessionRuntimeOwner)


def _forward_message() -> dict[str, object]:
    return {
        "type": "task.dispatch",
        "seq": 7,
        "session_id": "agent-session",
        "message_id": "message-1",
        "cid": "cid-1",
        "sid": "sid-1",
        "payload": {
            "turn_id": "turn_remote", "session_mode": "create",
            "call_id": "call-1",
            "message": "inspect workspace",
        },
    }


def _recording_mock(events: list[str], name: str, result=None) -> AsyncMock:
    def record(*_args, **_kwargs):
        events.append(name)
        return result

    return AsyncMock(side_effect=record)


def test_normalize_forward_request_requires_message() -> None:
    with pytest.raises(ValueError, match="payload.message must be a string"):
        normalize_forward_request({})

    with pytest.raises(ValueError, match="payload.message must be non-empty"):
        normalize_forward_request({"message": "  "})


def test_normalize_forward_request_preserves_message() -> None:
    assert normalize_forward_request({
        "message": " inspect ",
    }) == " inspect "


@pytest.mark.anyio
async def test_attachment_only_forward_reaches_the_canonical_turn_input() -> None:
    attachments=[{'kind':'image','data_url':'data:image/png;base64,AA==','filename':'shot.png','mime_type':'image/png'}]
    turn_runner=AsyncMock(return_value=RunResult(status='completed',assistant_text='image received'))
    host=SimpleNamespace(history_workspace='.')
    client=SimpleNamespace(send_task_started=AsyncMock(),send_task_completed=AsyncMock())
    request=AgentForwardRequest(message_id='image-message',call_id='image-call',cid='cid-image',sid='sid-image',
        payload={'turn_id':'image-turn','session_mode':'create','message':'','attachments':attachments})
    assert normalize_forward_request(request.payload)==''
    await AgentExecutor(turn_runner,turn_application=_turn_application()).execute(
        host,client,object(),SimpleNamespace(session_id='session'),request)
    assert turn_runner.await_args.kwargs['attachments']==attachments
    assert turn_runner.await_args.kwargs['message']==''
    client.send_task_completed.assert_awaited_once()


@pytest.mark.anyio
async def test_agent_executor_runs_message_and_sends_completion() -> None:
    result = RunResult(status="completed", assistant_text="done")
    turn_runner = AsyncMock(return_value=result)
    host = SimpleNamespace(history_workspace=".")
    client = SimpleNamespace(
        send_task_started=AsyncMock(),
        send_task_completed=AsyncMock(),
    )
    runtime = SimpleNamespace(session_id="agent-session")
    request = AgentForwardRequest(
        message_id="message-1",
        call_id="call-1",
        cid="cid-1",
        sid="sid-1",
        payload={
            "turn_id": "turn_remote", "session_mode": "create",
            "message": "inspect workspace",
            "metadata": {"origin": "server"},
        },
    )

    await AgentExecutor(
        turn_runner,
        turn_application=_turn_application(),
    ).execute(
        host,
        client,
        object(),
        runtime,
        request,
    )

    turn_runner.assert_awaited_once_with(
        host,
        source="web",
        message="inspect workspace",
        exec_env={"snapshot_id": "envsnap_subscription"},
        session_mode="create",
        turn_id="turn_remote",
        metadata={
            "origin": "server",
            "cid": "cid-1",
            "sid": "sid-1",
        },
    )
    client.send_task_started.assert_awaited_once()
    client.send_task_completed.assert_awaited_once()
    assert client.send_task_completed.await_args.kwargs["result"] == "done"


@pytest.mark.anyio
async def test_existing_remote_conversation_binds_before_continuing_with_server_turn_id():
    sequence = []
    bind = _recording_mock(sequence, "bind")
    run = _recording_mock(sequence, "run", RunResult(status="completed",assistant_text="continued"))
    host = SimpleNamespace(history_workspace=".",conversation=SimpleNamespace(bind=bind))
    client = SimpleNamespace(send_task_started=AsyncMock(),send_task_completed=AsyncMock())
    request = AgentForwardRequest(message_id="message",call_id="call",cid="same-cid",sid="same-sid",
        payload={"turn_id":"next-turn","session_mode":"existing","message":"继续"})
    await AgentExecutor(run,turn_application=_turn_application()).execute(
        host,client,SimpleNamespace(),SimpleNamespace(session_id="session"),request)
    assert sequence == ["bind","run"]
    bind.assert_awaited_once_with("same-cid","same-sid",source="web")
    assert run.await_args.kwargs["turn_id"] == "next-turn"


@pytest.mark.anyio
@pytest.mark.parametrize("same_conversation", [False, True])
async def test_forwarded_new_session_after_history_creates_then_continues(
    monkeypatch, same_conversation,
) -> None:
    previous_cid = new_cid()
    state = ConversationState(
        cid=previous_cid, sid=new_sid(previous_cid),
        turn_count=3, fork_source_available=True,
    )
    session, resources = _root_session(state)
    requests: list[TurnContext] = []

    async def capture_request(_runtime, preferences, execution, _operation, **_kwargs):
        request = execution.context
        requests.append(request)
        session.observe_kernel_turn(request.cid, request.sid, request.turn_id, terminal=True)
        return RunResult(status="completed")

    async def run_turn(host, **kwargs):
        return await root_runner_module.run_root_turn(
            host.conversation, kernel=SimpleNamespace(review=False),
            execution_runtime=SimpleNamespace(), **kwargs,
        )

    monkeypatch.setattr(root_runner_module, "execute_turn", capture_request)
    executor = AgentExecutor(run_turn, turn_application=_turn_application())
    client = SimpleNamespace(
        send_task_started=AsyncMock(), send_task_completed=AsyncMock(),
        send_task_failed=AsyncMock(),
    )
    cid = previous_cid if same_conversation else new_cid()
    sid = new_sid(cid)
    try:
        for index, mode in enumerate(("create", "existing")):
            await executor.execute(
                SimpleNamespace(conversation=session), client, SimpleNamespace(),
                SimpleNamespace(session_id="agent-session"),
                AgentForwardRequest(
                    message_id=f"message-{index}", call_id=f"call-{index}", cid=cid, sid=sid,
                    payload={"message": "inspect", "session_mode": mode, "turn_id": f"turn_remote_{index}"},
                ),
            )
            assert requests[-1].session_mode == mode
            assert (requests[-1].cid, requests[-1].sid, requests[-1].turn_id) == (cid, sid, f"turn_remote_{index}")
            if mode == "create":
                resources.store.load_context_usage.assert_not_called()
        assert client.send_task_completed.await_count == 2
        client.send_task_failed.assert_not_awaited()
        assert session.snapshot() == {"cid": cid, "sid": sid}
    finally:
        await executor.close()
        await session.end(reason="exit")


@pytest.mark.anyio
async def test_agent_executor_submits_frozen_forward_command() -> None:
    result = RunResult(status="completed", assistant_text="done")
    turn_runner = AsyncMock(return_value=result)

    class RecordingApplication(TurnApplication):
        def __init__(self) -> None:
            super().__init__(runtime_factory=SessionRuntimeOwner)
            self.command = None

        async def submit(self, command, executor):
            self.command = command
            return await super().submit(command, executor)

    application = RecordingApplication()
    client = SimpleNamespace(
        send_task_started=AsyncMock(),
        send_task_completed=AsyncMock(),
    )
    request = AgentForwardRequest(
        message_id="message-1",
        call_id="call-1",
        cid="cid-1",
        sid="sid-1",
        payload={
            "turn_id": "turn_remote", "session_mode": "create",
            "message": "inspect workspace",
            "metadata": {"origin": "server"},
        },
    )

    executor = AgentExecutor(turn_runner, turn_application=application)
    await executor.execute(
        SimpleNamespace(history_workspace="."),
        client,
        object(),
        SimpleNamespace(session_id="agent-session"),
        request,
    )

    assert application.command.command_id == "agent-forward:call-1"
    assert application.command.run_id == "agent-forward:sid-1:call-1"
    assert application.command.session_id == "sid-1"
    assert application.command.attachment_values() == []
    assert application.command.environment_snapshot_value() == {
        "snapshot_id": "envsnap_subscription",
    }
    assert application.command.extras_value() == {
        "cid": "cid-1",
        "sid": "sid-1",
        "call_id": "call-1",
        "message_id": "message-1",
        "session_mode": "create",
        "metadata": {
            "origin": "server",
            "cid": "cid-1",
            "sid": "sid-1",
        },
    }
    assert application.command.coordinates.turn_id == "turn_remote"
    await executor.close()


@pytest.mark.anyio
async def test_agent_executor_propagates_tui_turn_id() -> None:
    result = RunResult(status="completed", assistant_text="done")
    turn_runner = AsyncMock(return_value=result)
    host = SimpleNamespace(history_workspace=".")
    client = SimpleNamespace(
        send_task_started=AsyncMock(),
        send_task_completed=AsyncMock(),
    )
    request = AgentForwardRequest(
        message_id="message-1",
        call_id="call-1",
        cid="cid-1",
        sid="sid-1",
        payload={"message": "inspect workspace", "turn_id": "turn_remote", "session_mode": "create"},
    )

    await AgentExecutor(
        turn_runner,
        turn_application=_turn_application(),
    ).execute(
        host,
        client,
        object(),
        SimpleNamespace(session_id="agent-session"),
        request,
        turn_id="turn_remote",
    )

    assert turn_runner.await_args.kwargs["turn_id"] == "turn_remote"


@pytest.mark.anyio
async def test_agent_executor_reports_interrupted_result_as_cancelled() -> None:
    turn_runner = AsyncMock(return_value=RunResult(status="interrupted"))
    host = SimpleNamespace(history_workspace=".")
    client = SimpleNamespace(
        send_task_started=AsyncMock(),
        send_task_cancelled=AsyncMock(),
    )
    request = AgentForwardRequest(
        message_id="message-1",
        call_id="call-1",
        cid="cid-1",
        sid="sid-1",
        payload={"message": "inspect workspace", "turn_id": "turn_remote", "session_mode": "create"},
    )

    await AgentExecutor(
        turn_runner,
        turn_application=_turn_application(),
    ).execute(
        host,
        client,
        object(),
        SimpleNamespace(session_id="agent-session"),
        request,
    )

    client.send_task_cancelled.assert_awaited_once_with(
        ANY,
        session_id="agent-session",
        cid="cid-1",
        sid="sid-1",
        call_id="call-1",
        reason="user_interrupted",
    )


@pytest.mark.anyio
async def test_agent_executor_does_not_report_local_cancellation_as_remote_terminal() -> None:
    started = asyncio.Event()

    async def run_root_turn(_controller, **_kwargs):
        started.set()
        await asyncio.Future()

    host = SimpleNamespace(history_workspace=".")
    client = SimpleNamespace(
        send_task_started=AsyncMock(),
        send_task_cancelled=AsyncMock(),
    )
    request = AgentForwardRequest(
        message_id="message-1",
        call_id="call-1",
        cid="cid-1",
        sid="sid-1",
        payload={"message": "inspect workspace", "turn_id": "turn_remote", "session_mode": "create"},
    )

    task = asyncio.create_task(AgentExecutor(
        run_root_turn,
        turn_application=_turn_application(),
    ).execute(
        host,
        client,
        object(),
        SimpleNamespace(session_id="agent-session"),
        request,
    ))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    client.send_task_cancelled.assert_not_awaited()


@pytest.mark.anyio
async def test_agent_executor_reports_execution_failure() -> None:
    error = RuntimeError("execution failed")
    turn_runner = AsyncMock(side_effect=error)
    host = SimpleNamespace(history_workspace=".")
    client = SimpleNamespace(
        send_task_started=AsyncMock(),
        send_task_failed=AsyncMock(),
    )
    request = AgentForwardRequest(
        message_id="message-1",
        call_id="call-1",
        cid="cid-1",
        sid="sid-1",
        payload={"message": "inspect workspace", "turn_id": "turn_remote", "session_mode": "create"},
    )

    with pytest.raises(RuntimeError, match="execution failed"):
        await AgentExecutor(
            turn_runner,
            turn_application=_turn_application(),
        ).execute(
            host,
            client,
            object(),
            SimpleNamespace(session_id="agent-session"),
            request,
        )

    client.send_task_failed.assert_awaited_once_with(
        ANY,
        session_id="agent-session",
        cid="cid-1",
        sid="sid-1",
        call_id="call-1",
        error_type="RuntimeError",
        error_message="execution failed",
    )


@pytest.mark.anyio
async def test_terminal_outbox_resends_stable_envelope_until_ack() -> None:
    outbox = AgentStatusOutbox()
    client = SimpleNamespace(send_json=AsyncMock())
    runtime = _ws_runtime()
    request = AgentForwardRequest(
        message_id="message-1",
        call_id="call-1",
        cid="cid-1",
        sid="sid-1",
        payload={"message": "inspect workspace", "turn_id": "turn_remote", "session_mode": "create"},
    )
    first_connection = object()
    second_connection = object()

    outbox.bind(client, first_connection, runtime)
    await outbox.cancelled(
        request,
        session_id=runtime.session_id,
        reason="message_deleted",
    )
    first_envelope = client.send_json.await_args.args[1]

    outbox.unbind()
    outbox.bind(client, second_connection, runtime)
    await outbox.flush()
    resent_envelope = client.send_json.await_args.args[1]

    assert resent_envelope == first_envelope
    assert first_envelope["type"] == "task.cancelled"
    assert first_envelope["payload"]["reason"] == "message_deleted"

    await handle_server_message(
        SimpleNamespace(),
        client,
        second_connection,
        runtime,
        {
            "type": "ack",
            "payload": {"acked_message_id": first_envelope["message_id"]},
        },
        AgentLiveStatus(),
        on_ack=outbox.acknowledge,
    )

    assert outbox.pending == {}


@pytest.mark.anyio
async def test_agent_ws_enqueues_message_without_executing_it() -> None:
    events: list[str] = []
    host = SimpleNamespace()
    client = SimpleNamespace(
        send_task_received=_recording_mock(events, "received"),
    )
    runtime = SimpleNamespace(
        session_id="agent-session",
        forwarded_message_ids=None,
    )
    inbox = AgentInbox()

    seq = await handle_server_message(
        host,
        client,
        object(),
        runtime,
        _forward_message(),
        AgentLiveStatus(),
        InboxForwardHandler(inbox),
    )

    assert seq == 7
    assert events == ["received"]
    assert client.send_task_received.await_args.kwargs["disposition"] == "queued"
    assert [item.request.message_id for item in inbox.pending_items()] == [
        "message-1"
    ]


@pytest.mark.anyio
async def test_agent_ws_replay_acknowledges_without_duplicate_inbox_item() -> None:
    host = SimpleNamespace()
    client = SimpleNamespace(
        send_task_received=AsyncMock(),
    )
    runtime = SimpleNamespace(
        session_id="agent-session",
        forwarded_message_ids=None,
    )
    connection = object()
    live_status = AgentLiveStatus()
    message = _forward_message()
    inbox = AgentInbox()
    handler = InboxForwardHandler(inbox)

    await handle_server_message(
        host, client, connection, runtime, message, live_status, handler
    )
    await handle_server_message(
        host, client, connection, runtime, message, live_status, handler
    )

    await handle_server_message(
        host, client, connection, runtime, {**message, "message_id": "redelivery"}, live_status, handler
    )
    assert client.send_task_received.await_count == 3
    assert len(inbox.items) == 1


@pytest.mark.anyio
async def test_ordered_receipts_survive_disconnect_and_unknown_input_is_not_replayed():
    from agent.protocol import SteerTurnInput

    runtime = _ws_runtime()
    request = AgentForwardRequest("msg", "call", "cid", "sid", {"turn_id": "turn_remote"})
    outbox = AgentStatusOutbox()
    client = SimpleNamespace(send_json=AsyncMock())
    outbox.bind(client, object(), runtime)
    progress = await outbox.started(request, session_id=runtime.session_id)
    started = client.send_json.await_args.args[1]
    outbox.unbind()
    progress("text.delta", "one", "a")
    progress("text.delta", " two", "a")
    progress("tool.started", "exec_command", "cmd")
    progress("tool.completed", "exec_command", "cmd")
    process = SimpleNamespace(steer=AsyncMock(return_value=None))
    value = SteerTurnInput("new-input", "change")
    progress.submit_input(process, value)
    progress.submit_input(process, value)
    await progress.inputs["new-input"]
    process.steer.assert_awaited_once()
    await outbox.completed(request, session_id=runtime.session_id, result="answer")
    outbox.bind(client, object(), runtime)
    await outbox.flush()
    frames = [item.args[1] for item in client.send_json.await_args_list[1:]]
    assert frames[0] == started
    assert [frame["type"] for frame in frames] == [
        "task.started", "task.event", "task.event", "task.event", "task.input", "task.completed",
    ]
    assert [frame["payload"]["seq"] for frame in frames[1:4]] == [1, 2, 3]
    assert frames[1]["payload"]["text"] == "one two"
    assert frames[2]["payload"]["tool_id"] == frames[3]["payload"]["tool_id"] == "cmd"
    assert frames[4]["payload"]["status"] == "uncertain"
    assert frames[-1]["payload"] == {"call_id": "call", "result": "answer"}
    for frame in frames:
        outbox.acknowledge(frame["message_id"])
    assert not outbox.pending and not outbox.active


@pytest.mark.anyio
async def test_agent_ws_marks_auto_run_receipt_intent() -> None:
    client = SimpleNamespace(send_task_received=AsyncMock())
    runtime = SimpleNamespace(
        session_id="agent-session",
        forwarded_message_ids=None,
    )

    await handle_server_message(
        SimpleNamespace(),
        client,
        object(),
        runtime,
        _forward_message(),
        AgentLiveStatus(),
        InboxForwardHandler(
            AgentInbox(),
            disposition_resolver=lambda: "auto_run",
        ),
    )

    assert client.send_task_received.await_args.kwargs["disposition"] == "auto_run"


@pytest.mark.anyio
async def test_agent_client_serializes_receipt_disposition() -> None:
    client = AgentClient(base_url="https://example.test")
    client.send_json = AsyncMock()
    connection = object()

    await client.send_task_received(
        connection,
        session_id="agent-session",
        cid="cid-1",
        sid="sid-1",
        call_id="call-1",
        acked_message_id="message-1",
        disposition="auto_run",
    )

    envelope = client.send_json.await_args.args[1]
    assert envelope["type"] == "task.received"
    assert envelope["payload"] == {
        "call_id": "call-1",
        "acked_message_id": "message-1",
        "disposition": "auto_run",
    }


@pytest.mark.anyio
async def test_agent_ws_adds_message_before_acknowledging_it() -> None:
    events: list[str] = []

    class RecordingInbox(AgentInbox):
        def add(self, request: AgentForwardRequest):
            events.append("added")
            return super().add(request)

    client = SimpleNamespace(
        send_task_received=_recording_mock(events, "received"),
    )
    runtime = SimpleNamespace(
        session_id="agent-session",
        forwarded_message_ids=None,
    )

    await handle_server_message(
        SimpleNamespace(),
        client,
        object(),
        runtime,
        _forward_message(),
        AgentLiveStatus(),
        InboxForwardHandler(
            RecordingInbox(),
            changed_callback=lambda: events.append("changed"),
        ),
    )

    assert events == ["added", "received", "changed"]


@pytest.mark.anyio
async def test_agent_heartbeat_does_not_change_visible_listener_status() -> None:
    client = SimpleNamespace(send_pong=AsyncMock())
    connection = object()
    runtime = SimpleNamespace(session_id="agent-session")
    status = AgentLiveStatus(
        title="Subscription Online",
        detail="Waiting for Server Tasks",
    )

    seq = await handle_server_message(
        SimpleNamespace(),
        client,
        connection,
        runtime,
        {"type": "ping", "seq": None},
        status,
    )

    assert seq is None
    assert status.snapshot() == (
        "Subscription Online",
        "Waiting for Server Tasks",
    )
    client.send_pong.assert_awaited_once_with(
        connection,
        session_id="agent-session",
    )


@pytest.mark.anyio
async def test_agent_ready_notifies_listener_readiness() -> None:
    ready = Mock()
    runtime = SimpleNamespace(
        session_id="agent-session",
        ready_received=False,
        resume_pending=False,
    )
    status = AgentLiveStatus()

    seq = await handle_server_message(
        SimpleNamespace(),
        SimpleNamespace(),
        object(),
        runtime,
        {"type": "ready", "seq": None, "payload": {}},
        status,
        on_ready=ready,
    )

    assert seq is None
    assert runtime.ready_received
    assert status.snapshot() == (
        "Subscription Online",
        "Handshake complete, waiting for tasks",
    )
    ready.assert_called_once_with()


@pytest.mark.anyio
async def test_agent_non_ready_messages_do_not_notify_readiness() -> None:
    ready = Mock()
    client = SimpleNamespace(send_pong=AsyncMock())
    runtime = SimpleNamespace(session_id="agent-session")

    await handle_server_message(
        SimpleNamespace(),
        client,
        object(),
        runtime,
        {"type": "ping", "seq": None},
        AgentLiveStatus(),
        on_ready=ready,
    )

    ready.assert_not_called()


@pytest.mark.anyio
async def test_agent_replay_validates_whole_batch_before_task_delivery() -> None:
    runtime = _ws_runtime()
    runtime.last_acked_seq = 6
    runtime.resume_pending = True
    runtime.ready_received = True
    runtime.replay_next_seq = 9
    handler = SimpleNamespace(handle=AsyncMock())
    first = _forward_message()
    gap = {**first, "seq": 9, "message_id": "message-2"}
    message = {
        "type": "replay.batch", "seq": None, "session_id": runtime.session_id,
        "payload": {"from_seq": 7, "to_seq": 8, "messages": [first, gap]},
    }
    args = (SimpleNamespace(), SimpleNamespace(), SimpleNamespace(), runtime, message, AgentLiveStatus(), handler)
    with pytest.raises(AgentWsProtocolError, match="discontinuous replay"):
        await handle_server_message(*args)
    assert runtime.resume_pending and runtime.last_acked_seq == 6
    handler.handle.assert_not_awaited()
    gap["seq"] = 8
    assert await handle_server_message(*args) == 8
    assert handler.handle.await_count == 2
    assert not runtime.resume_pending
    with pytest.raises(AgentWsProtocolError, match="unexpected replay"):
        await handle_server_message(*args)


@pytest.mark.anyio
async def test_transient_frame_cannot_advance_cursor() -> None:
    with pytest.raises(AgentWsProtocolError, match="unexpected transient sequence"):
        await handle_server_message(
            SimpleNamespace(), SimpleNamespace(), SimpleNamespace(), _ws_runtime(),
            {"type": "ready", "seq": 1, "payload": {}}, AgentLiveStatus(),
        )


@pytest.mark.anyio
async def test_agent_receive_stops_cleanly_when_listener_is_closed() -> None:
    stop_event = asyncio.Event()
    stop_event.set()
    client = SimpleNamespace(recv_json=AsyncMock())

    with pytest.raises(asyncio.CancelledError):
        await recv_json_or_stop(client, object(), stop_event)


class _WsContext(object):
    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.exited = asyncio.Event()

    async def __aenter__(self):
        self.entered.set()
        return self

    async def __aexit__(self, _error_type, _error, _traceback) -> None:
        self.exited.set()


def _ws_runtime() -> AgentSessionRuntime:
    return AgentSessionRuntime(
        session_id="agent-session",
        ws_token="token",
        resume_token=None,
        credential=None,
        web_url=None,
        ws_url=None,
        device_id="device-1",
        client_version="1.0.0",
    )


@pytest.mark.parametrize("field", ["turn_id", "session_mode"])
def test_dispatch_requires_turn_coordinates_before_receipt(field):
    frame = _forward_message()
    del frame["payload"][field]
    assert parse_forward_request(_ws_runtime(), frame) is None


def _waiting_ws_client(context: _WsContext, receive_started: asyncio.Event):
    async def recv_json(_connection):
        receive_started.set()
        await asyncio.Event().wait()

    return SimpleNamespace(
        connect_ws=AsyncMock(return_value=context),
        send_hello=AsyncMock(),
        recv_json=recv_json,
    )


def _ws_host() -> SimpleNamespace:
    return SimpleNamespace(
        lifecycle=ProcessLifecycle(),
        conversation=SimpleNamespace(
            fresh_pref_config=AsyncMock(return_value={"primary": {}}),
        ),
    )


@pytest.mark.anyio
async def test_reconnect_requests_first_unacknowledged_task_at_zero() -> None:
    context = _WsContext()
    client = _waiting_ws_client(context, asyncio.Event())
    client.send_resume = AsyncMock()
    runtime = _ws_runtime()
    runtime.resume_pending = True
    client.recv_json = AsyncMock(side_effect=[
        {"type": "ready", "seq": None, "payload": {}},
        {"type": "resume.result", "seq": None, "session_id": runtime.session_id,
         "payload": {"resumable": True, "next_seq": 2, "replay_from_seq": 1, "replay_to_seq": 1}},
        {"type": "replay.batch", "session_id": runtime.session_id, "seq": None,
         "payload": {"from_seq": 1, "to_seq": 1, "messages": [{**_forward_message(), "seq": 1}]}},
        OSError("disconnected"),
    ])
    handler = SimpleNamespace(handle=AsyncMock())
    ready = Mock(side_effect=lambda: handler.handle.assert_awaited_once())
    with pytest.raises(OSError, match="disconnected"):
        await connect_once(_ws_host(), client, runtime, AgentLiveStatus(), handler, on_ready=ready)
    ready.assert_called_once()
    assert client.send_resume.await_args.kwargs["last_acked_seq"] == 0
    assert runtime.last_acked_seq == 1 and not runtime.resume_pending
    handler.handle.assert_awaited_once()


@pytest.mark.anyio
async def test_agent_ready_timeout_closes_websocket_context() -> None:
    context = _WsContext()
    receive_started = asyncio.Event()
    client = _waiting_ws_client(context, receive_started)

    with pytest.raises(TimeoutError, match="did not send ready"):
        await connect_once(
            _ws_host(),
            client,
            _ws_runtime(),
            AgentLiveStatus(),
            ready_timeout_sec=0.01,
        )

    assert receive_started.is_set()
    assert context.exited.is_set()


@pytest.mark.anyio
async def test_agent_listener_cancellation_closes_websocket_context() -> None:
    context = _WsContext()
    receive_started = asyncio.Event()
    client = _waiting_ws_client(context, receive_started)
    disconnected = Mock()
    task = asyncio.create_task(connect_once(
        _ws_host(),
        client,
        _ws_runtime(),
        AgentLiveStatus(),
        on_disconnected=disconnected,
    ))
    await receive_started.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert context.exited.is_set()
    disconnected.assert_called_once_with()
