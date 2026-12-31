from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.adapters.protocol.native_callbacks import HostCallbacks
from agent.domain.mcp_elicitation import ElicitationResponse
from agent.domain.policies import preset_permissions

pytestmark = pytest.mark.anyio


def approval(choice):
    return ElicitationResponse("accept", (("scope", choice),))


def setup_host(*choices, preset="auto", computer=True, registered=True):
    context = SimpleNamespace(
        sid="local", turn_id="local-turn", agent=SimpleNamespace(agent_id="root"),
        permissions=preset_permissions(preset),
    )
    host = HostCallbacks(context, {}, {}, AsyncMock())
    host.active_turn = ("thread", "turn")
    host.elicitation.request_elicitation.side_effect = [
        approval(choice) if choice not in ("cancel", "decline") else ElicitationResponse(choice)
        for choice in choices
    ]
    if registered:
        config = {"env": {"SKY_SURFACES": "computer" if computer else ""}}
        host.bind_sky(config)
        assert config["env"]["SKY_AUTHORIZATION"] == "host-v1"
    return host


async def ask(host, action="script", step=0, *, outer=None, expected="accept", **extra):
    thread, turn = host.active_turn
    info = {
        "version": 1, "threadId": thread, "turnId": turn, "callId": "call", "session": "session",
        "action": action, "step": step, **extra,
    }
    result = await host.answer("mcpServer/elicitation/request", {
        "mode": "form", "threadId": thread, "turnId": turn, "serverName": "cua_repl",
        "requestedSchema": {"type": "object", "properties": {"allow": {"type": "boolean"}}, "required": ["allow"]},
        "_meta": {"sky/authorization": info}, "message": "fixture", **(outer or {}),
    })
    assert result == {"action": expected, "content": {"allow": True} if expected == "accept" else None, "_meta": None}


async def test_system_permission_recheck_remains_interactive_with_a_turn_grant():
    host = setup_host("computer", "settings", "recheck")
    await ask(host)
    await ask(host, "list_windows", 1)
    for choice in ("settings", "recheck"):
        result = await host.answer("mcpServer/elicitation/request", {
            "mode": "form", "threadId": "thread", "turnId": "turn", "serverName": "cua_repl",
            "message": "Accessibility\nEnable access for the app shown by macOS.",
            "requestedSchema": {
                "type": "object", "required": ["scope"], "properties": {"scope": {
                    "type": "string", "title": "System permission",
                    "oneOf": [{"const": "recheck", "title": "Recheck"}, {"const": "settings", "title": "Settings…"}],
                }},
            },
        })
        assert result == {"action": "accept", "content": {"scope": choice}, "_meta": None}
    assert host.elicitation.request_elicitation.await_count == 3


async def test_one_interaction_covers_multiple_cells_only_in_the_first_window():
    host = setup_host("computer", "cancel")
    await ask(host)
    await ask(host, "list_windows", 1)
    await ask(host, "activate", 2, target="one")
    await ask(host, "observe", 3, target="one")
    await ask(host, "invoke", 4, target="one", control="Increment counter")
    await ask(host, "screenshot", 5, target="one")
    await ask(host, callId="two")
    await ask(host, "list_windows", 1, callId="two")
    await ask(host, "observe", 2, callId="two", target="one")
    host.elicitation.request_elicitation.assert_awaited_once()
    await ask(host, "observe", 3, callId="two", target="another", expected="cancel")
    await ask(host, callId="three", expected="decline")
    assert host.elicitation.request_elicitation.await_count == 2


async def test_window_read_cannot_elevate_or_carry_across_reset():
    host = setup_host("list", "read", "capture", "control", "decline")
    await ask(host)
    await ask(host, "list_windows", 1)
    await ask(host, "observe", 2, target="one")
    await ask(host, "observe", 3, target="one")
    await ask(host, "screenshot", 4, target="one")
    await ask(host, "observe", 5, target="one")
    await ask(host, "invoke", 6, control="Next", target="one")
    await ask(host, "reset", 7)
    await ask(host, "list_windows", 8, expected="decline")
    assert host.elicitation.request_elicitation.await_count == 5


@pytest.mark.parametrize("action, fields", [
    ("invoke", {"control": "Send message"}), ("invoke", {"control": "删除文件"}),
    ("set_value", {"control": "Password"}), ("invoke", {}), ("click", {}),
    ("press_key", {"keys": ["ENTER"]}), ("type_text", {}), ("drag", {}),
])
async def test_sensitive_action_always_needs_independent_confirmation(action, fields):
    host = setup_host("computer", "once", "decline")
    await ask(host)
    await ask(host, action, 1, target="one", **fields)
    await ask(host, action, 2, target="one", expected="decline", **fields)
    assert host.elicitation.request_elicitation.await_count == 3
    question = host.elicitation.request_elicitation.await_args.args[0]
    assert question.fields[0].choices == (("once", "Allow"),)


@pytest.mark.parametrize("update", [
    {"threadId": "another"}, {"turnId": "previous"}, {"step": True}, {"version": True}, {"version": 2},
    {"outer": {"serverName": "other"}}, {"outer": {"environmentId": "remote"}},
    {"outer": {"requestedSchema": {"type": "object"}}}, {"outer": {"turnId": "stale"}},
    {"action": "invoke", "target": "fake"}, {"action": "unknown"}, {"callId": ""},
])
async def test_unverified_identity_or_invalid_action_never_reaches_ui(update):
    host = setup_host()
    await ask(host, **update, expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()


async def test_external_server_cannot_claim_a_trusted_name_even_with_full_access():
    host = setup_host(preset="full-access", registered=False)
    await ask(host, expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()


async def test_full_access_still_checks_capabilities_order_and_replays():
    host = setup_host(preset="full-access", computer=False)
    await ask(host)
    await ask(host, "list_windows", 1, expected="decline")
    host = setup_host(preset="full-access")
    await ask(host)
    await ask(host, "list_windows", 1)
    await ask(host, "list_windows", 1, expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()


async def test_new_physical_turn_or_worker_generation_discards_grants():
    host = setup_host("computer", "scripts", "scripts")
    await ask(host)
    await ask(host, callId="next", session="new")
    await ask(host, callId="stale", expected="decline")
    host.active_turn = ("thread", "turn2")
    await ask(host)
    assert host.elicitation.request_elicitation.await_count == 3


async def test_late_approval_does_not_survive_turn_change():
    host = setup_host()

    async def interrupt(_):
        host.active_turn = None
        return approval("computer")

    host.elicitation.request_elicitation.side_effect = interrupt
    await ask(host, expected="cancel")


async def test_read_only_does_not_offer_input_or_authorize_it():
    host = setup_host("list", "read", preset="read-only")
    await ask(host)
    await ask(host, "observe", 1, target="one")
    await ask(host, "invoke", 2, target="one", control="Next", expected="decline")
    for call in host.elicitation.request_elicitation.await_args_list:
        assert not {"computer", "control"}.intersection(dict(call.args[0].fields[0].choices))


async def test_listing_does_not_authorize_launch_system_changes_or_browser_execution():
    host = setup_host("list", "once", "once", "once", "decline", registered=False)
    host.bind_sky({"env": {"SKY_SURFACES": "computer,browser"}})
    await ask(host)
    await ask(host, "find_app", 1)
    await ask(host, "launch_app", 2)
    await ask(host, "request_input", 3)
    await ask(host, "browser", 4)
    await ask(host, "page_script", 5, expected="decline")
    assert host.elicitation.request_elicitation.await_count == 5
