# -*- coding: utf-8 -*-

import asyncio
import io
import json
import threading
from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest

from agent.adapters.protocol.activity_events import TurnActivityProjector
from agent.adapters.protocol.native import NativeOutput
from agent.adapters.protocol.native_config import NativeRuntime
from agent.ports.content import ResponseIdentity
from agent.ports.output import (
    OutputSurfaceContext,
    RetryChanged,
)
from frontends.output.jsonl import (
    JsonContentSink,
    JsonOutputState,
)
from protocol.eidos import client as native_api
from protocol.schema import eidos as api


@pytest.mark.anyio
async def test_kernel_retries_interrupted_model_stream_and_replaces_only_partial_text(tmp_path, repository_root):
    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if binary is None or not binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    runtime = NativeRuntime(binary, tmp_path / "kernel")
    requests = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def emit(kind, **params):
                payload = json.dumps({"type": kind, **params})
                self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode())

            attempt = len(requests)
            response = {"id": f"resp_{attempt}", "status": "in_progress", "output": []}
            emit("response.created", response=response)
            item = {"type": "message", "id": "same-id", "role": "assistant", "content": []}
            if attempt == 1:
                emit("response.output_item.added", output_index=0, item=item)
                emit("response.output_text.delta", item_id=item["id"], output_index=0, content_index=0, delta="partial")
                return
            item["content"] = [{"type": "output_text", "text": "complete"}]
            emit("response.output_item.done", output_index=0, item=item)
            response.update(status="completed", output=[item])
            emit("response.completed", response=response)

    stdout = io.StringIO()
    content = JsonContentSink(JsonOutputState(Mock(), stdout))
    scope = OutputSurfaceContext(surface_id="surface", cid="client", sid="session", turn_id="turn", agent_id="root")
    activity = AsyncMock()
    sink = NativeOutput(
        SimpleNamespace(content=content, presentation=AsyncMock()), Mock(),
        ResponseIdentity(scope.turn_id, 1, 1, 1), {}, {}, TurnActivityProjector(scope, activity), set(),
    )
    await sink.finish_item("earlier", "settled")
    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as model, native_api.ReceiptStore() as store:
        worker = threading.Thread(target=model.serve_forever, daemon=True)
        worker.start()
        try:
            config = await runtime.configure(str(tmp_path), {
                "model_provider": "local", "model": "test",
                "model_providers": {"local": {"wire_api": "responses", "base_url": f"http://127.0.0.1:{model.server_port}/v1"}},
            }, store)
            async with asyncio.timeout(30), native_api.EidosClient(config, handler=AsyncMock()) as client:
                await client.initialize()
                thread = await client.thread_start({"cwd": str(tmp_path), "sandbox": "read-only"})
                sink.source_thread = (thread.thread.id, client)
                turn = await client.turn_start(thread.thread.id, [{"type": "text", "text": "test"}])
                result = await sink.stream(client, turn.turn.id)
        finally:
            model.shutdown()
            worker.join()
    assert result.ok and len(requests) == 2
    assert sink.segments == {"earlier": "settled", "same-id": "complete"}
    records = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert [entry["item"]["text"] for entry in records if "item" in entry] == ["settled", "partial", "complete"]
    assert records[2]["type"] == "response.superseded" and records[2]["invalidated_item_ids"] == ["same-id"]
    assert records[-1]["item"]["id"] != "same-id"
    assert records[-1]["item"]["attempt"] == 2
    retry = activity.emit_batch.await_args.args[0]
    assert len(retry) == 1 and retry[0].state == "started" and retry[0].attempt == 2
    released = [call.args[0] for call in activity.emit.await_args_list if isinstance(call.args[0], RetryChanged)]
    assert len(released) == 1 and released[0].state == "completed" and released[0].attempt == 2


@pytest.mark.anyio
async def test_only_retryable_errors_from_current_thread_and_turn_change_presentation():
    identity = ResponseIdentity("turn", 1, 1, 1)
    activity = AsyncMock()
    sink = NativeOutput(AsyncMock(), Mock(), identity, {}, {}, activity, set(), source_thread=("thread", Mock()))
    for thread, turn, retry in [("other", "turn", True), ("thread", "old", True), ("thread", "turn", False)]:
        event = api.ErrorNotification(thread_id=thread, turn_id=turn, will_retry=retry, error={"message": "failure"})
        assert await sink.consume(event, "turn") is None
    assert sink.identity == identity
    assert not activity.mock_calls
