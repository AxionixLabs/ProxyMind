from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.adapters.protocol.native_terminals import NativeTerminals


@pytest.fixture
def terminals():
    pytest.importorskip("agent_runtime")
    client = SimpleNamespace(request=AsyncMock())
    connection = SimpleNamespace(tid="thread", client=client)
    sessions = SimpleNamespace(connections={("c", "s"): connection})
    owner = SimpleNamespace(cid="c", sid="s")
    adapter = NativeTerminals(sessions, owner)
    row = {
        "itemId": "cmd", "processId": "17", "command": "sleep 9", "cwd": "/work",
        "osPid": None, "cpuPercent": None, "rssKb": None,
    }
    return adapter, connection, row


@pytest.mark.anyio
async def test_inactive_conversation_never_starts_a_kernel(terminals):
    adapter, connection, _ = terminals
    adapter.conversation.sid = "other"
    assert await adapter.running() == ()
    assert await adapter.stop_all() == ()
    connection.client.request.assert_not_awaited()


@pytest.mark.anyio
async def test_paged_terminal_listing_checks_cursor_and_original_connection(terminals):
    adapter, connection, row = terminals

    def request(method, params, *, response_model):
        assert method == "thread/backgroundTerminals/list"
        if "cursor" not in params:
            assert params == {"threadId": "thread"}
            return response_model.model_validate({"data": [row], "nextCursor": "next"})
        assert params == {"threadId": "thread", "cursor": "next"}
        return response_model.model_validate({"data": [{**row, "itemId": "next", "processId": "23"}]})

    connection.client.request.side_effect = request
    assert [item.process_id for item in await adapter.running()] == ["17", "23"]


@pytest.mark.anyio
async def test_repeated_terminal_cursor_aborts_before_termination(terminals):
    adapter, connection, _ = terminals
    connection.client.request.return_value = SimpleNamespace(data=[], next_cursor="loop")
    with pytest.raises(RuntimeError, match="terminal cursor"):
        await adapter.stop_all()
    assert [call.args[0] for call in connection.client.request.await_args_list] == [
        "thread/backgroundTerminals/list", "thread/backgroundTerminals/list",
    ]


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["session", "connection", "thread", "process", "malformed", "duplicate"])
async def test_stale_or_ambiguous_terminal_never_receives_termination(terminals, change):
    adapter, connection, row = terminals

    def request(method, params, *, response_model):
        assert method == "thread/backgroundTerminals/list"
        if change == "session":
            adapter.conversation.sid = "other"
        elif change == "connection":
            adapter.sessions.connections["c", "s"] = SimpleNamespace(tid="thread")
        elif change == "thread":
            connection.tid = "other"
        elif change == "process" and connection.client.request.await_count == 2:
            return response_model.model_validate({"data": [{**row, "itemId": "new-call"}]})
        elif change == "malformed":
            return response_model.model_validate({"data": [{**row, "processId": 17}]})
        elif change == "duplicate":
            return response_model.model_validate({"data": [row, row]})
        return response_model.model_validate({"data": [row]})

    connection.client.request.side_effect = request
    if change == "process":
        assert await adapter.stop_all() == ("17",)
    else:
        with pytest.raises(RuntimeError):
            await adapter.stop_all()


@pytest.mark.anyio
@pytest.mark.parametrize("result", [True, False, None])
async def test_stop_uses_process_id_and_never_replays_ambiguous_result(terminals, result):
    adapter, connection, row = terminals

    def request(method, params, *, response_model):
        if method == "thread/backgroundTerminals/list":
            return response_model.model_validate({"data": [{**row, "osPid": 9999}]})
        assert method == "thread/backgroundTerminals/terminate"
        assert params == {"threadId": "thread", "processId": "17"}
        if result is None:
            raise TimeoutError
        return response_model.model_validate({"terminated": result})

    connection.client.request.side_effect = request
    assert await adapter.stop_all() == (() if result else ("17",))
    assert connection.client.request.await_count == 3
