import asyncio
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest

from agent.adapters.protocol.native_callbacks import HostCallbacks


@pytest.mark.anyio
async def test_file_approval_joins_only_the_matching_live_change():
    sdk = pytest.importorskip("agent_runtime.generated.v2_all")
    coordinator = AsyncMock()
    coordinator.request_outcome.return_value = SimpleNamespace(decision="accept")
    host = HostCallbacks(SimpleNamespace(
        approval_coordinator=coordinator, permissions=SimpleNamespace(approval_policy="on-request"),
        turn_id="key", cwd="/work",
    ), Mock(), {}, {}, None)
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
