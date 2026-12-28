import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.adapters.protocol.native_callbacks import HostCallbacks
from agent.domain.mcp_elicitation import ElicitationResponse


@pytest.fixture
def kernel_form():
    context = SimpleNamespace(sid="s", turn_id="host-turn", agent=SimpleNamespace(agent_id="root"))
    host = HostCallbacks(context, {}, {}, AsyncMock())
    host.active_turn = ("thread", "kernel-turn")
    params = {
        "mode": "form", "serverName": "docs", "threadId": "thread", "turnId": "kernel-turn",
        "message": "How many?", "requestedSchema": {
            "type": "object", "properties": {"count": {"type": "integer", "minimum": 1}},
            "required": ["count"],
        },
    }
    return host, params


@pytest.mark.anyio
@pytest.mark.parametrize(("response", "action", "content"), [
    (ElicitationResponse("accept", (("count", 2),)), "accept", {"count": 2}),
    (ElicitationResponse("accept", (("count", 0),)), "decline", None),
    (ElicitationResponse("cancel"), "cancel", None),
    (ElicitationResponse("decline"), "decline", None),
])
async def test_kernel_mcp_form_uses_existing_input_queue(kernel_form, response, action, content):
    host, params = kernel_form
    handler = host.elicitation.request_elicitation
    handler.return_value = response
    result = await host.answer("mcpServer/elicitation/request", params)
    assert result == {"action": action, "content": content, "_meta": None}
    handler.assert_awaited_once()
    request = handler.await_args.args[0]
    assert request.server == "docs"
    assert request.invocation.turn_id == "host-turn"
    assert request.fields[0].name == "count"


@pytest.mark.anyio
@pytest.mark.parametrize("change", [
    {"turnId": None}, {"threadId": "other"}, {"turnId": "other"},
    {"serverName": "docs\nother"}, {"mode": "url"}, {"mode": "openai/userVerification"},
    {"_meta": {"approval": True}},
    {"requestedSchema": {"type": "object", "properties": {"password": {"type": "string"}}}},
])
async def test_kernel_mcp_form_rejects_unbound_or_unsupported_requests(kernel_form, change):
    host, params = kernel_form
    result = await host.answer("mcpServer/elicitation/request", {**params, **change})
    assert result == {"action": "decline", "content": None, "_meta": None}
    host.elicitation.request_elicitation.assert_not_awaited()


@pytest.mark.anyio
async def test_kernel_mcp_form_discards_late_response(kernel_form):
    host, params = kernel_form

    async def finish_turn(request):
        host.active_turn = None
        return ElicitationResponse("accept", (("count", 2),))

    host.elicitation.request_elicitation.side_effect = finish_turn
    result = await host.answer("mcpServer/elicitation/request", params)
    assert result == {"action": "cancel", "content": None, "_meta": None}


@pytest.mark.anyio
async def test_file_approval_joins_only_the_matching_live_change():
    sdk = pytest.importorskip("agent_runtime.generated.v2_all")
    coordinator = AsyncMock()
    coordinator.request_outcome.return_value = SimpleNamespace(decision="accept")
    host = HostCallbacks(SimpleNamespace(
        approval_coordinator=coordinator, permissions=SimpleNamespace(approval_policy="on-request"),
        turn_id="key", cwd="/work",
    ), {}, {}, None)
    item = sdk.FileChangeThreadItem.model_validate({
        "type": "fileChange", "id": "op", "status": "inProgress", "changes": [
            {"path": "new.txt", "kind": {"type": "add"}, "diff": "new text\n"},
            {"path": "old.txt", "kind": {"type": "delete"}, "diff": "old text\n"},
            {"path": "a.txt", "kind": {"type": "update", "move_path": "b.txt"},
             "diff": "@@ -1 +1 @@\n-before\n+after\n\nMoved to: b.txt"},
        ],
    })
    method = "item/fileChange/requestApproval"
    params = {"threadId": "thread", "turnId": "turn", "itemId": item.id}
    assert await host.answer(method, {"itemId": item.id}) == {"decision": "decline"}
    await host.file_change("thread", "previous", item, completed=False)
    await host.file_change("other", "turn", item, completed=False)
    await host.file_change("thread", "turn", item, completed=False)
    await host.file_change("thread", "turn", item, completed=True)
    pending = asyncio.create_task(host.answer(method, params))
    await asyncio.sleep(0)
    coordinator.request_outcome.assert_not_awaited()
    await host.file_change("thread", "turn", item, completed=False)
    assert await pending == {"decision": "accept"}
    approval = coordinator.request_outcome.await_args.args[0]
    assert approval["files"] == ["new.txt", "old.txt", "a.txt", "b.txt"]
    assert all(text in approval["patch"] for text in ("+new text", "-old text", "-before", "+after", "b.txt"))
