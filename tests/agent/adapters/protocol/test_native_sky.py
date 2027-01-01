import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.adapters.protocol.native_callbacks import HostCallbacks
from agent.domain.mcp_elicitation import ElicitationResponse
from agent.domain.policies import preset_permissions

pytestmark = pytest.mark.anyio


def approval(choice):
    return ElicitationResponse("accept", (("scope", choice),))


def setup_host(*choices, preset="auto", computer=True, registered=True, primary=False):
    context = SimpleNamespace(
        sid="local", turn_id="local-turn", agent=SimpleNamespace(agent_id="root"),
        permissions=preset_permissions(preset),
    )
    host = HostCallbacks(context, {}, AsyncMock())
    host.active_turn = ("thread", "turn")
    host.elicitation.request_elicitation.side_effect = [
        approval(choice) if choice not in ("cancel", "decline") else ElicitationResponse(choice)
        for choice in choices
    ]
    if registered:
        config = {"env": {"SKY_SURFACES": "computer" if computer else ""}}
        if primary:
            config["env"]["SKY_COMPUTER_SCOPE"] = "desktop"
        host.bind_sky(config)
        assert config["env"]["SKY_AUTHORIZATION"] == "host-v1"
    return host


async def ask(host, action="script", step=0, *, outer=None, expected="accept", device_step=None,
              proposal=None, review=None, **extra):
    thread, turn = host.active_turn
    info = {
        "version": 1, "threadId": thread, "turnId": turn, "callId": "call", "session": "session",
        "action": action, "step": step, **({"appId": "editor"} if "target" in extra else {}), **extra,
    }
    if action in ("script", "result") or action == "reset" and step == 0:
        sky = host._sky
        info.setdefault("surface", "computer" if sky and sky.computer else "browser" if sky and sky.browser else "isolated")
        if action != "result":
            info.setdefault("code", "fixture" if action == "script" else "")
            info.setdefault("timeoutMs", 30000)
    elif action not in {"origin", "browser", "browser_input", "page_script", "upload", "download"}:
        kind = "observe" if action == "screenshot" else action
        point = {"x": 120, "y": 80}
        fields = {
            "verify_state": {"text": "Saved"}, "changes": {"base": ""},
            "set_state": {"target": {"element": 0}, "field": "checked", "value": True},
            "invoke_menu": {"path": ["File", "Delete"]},
            "observe": {"screenshot": action == "screenshot"}, "find_app": {"name": "Editor"},
            "invoke": {"target": {"element": 0}}, "set_value": {"target": {"element": 1}, "text": "ok"},
            "type_text": {"text": "ok"}, "click": {"target": point, "button": "left", "count": 1},
            "move": {"target": point, "durationMs": 0},
            "drag": {"start": point, "end": {"x": 2, "y": 1}, "durationMs": 150},
        }.get(kind, {})
        if kind == "press_key" and "keys" in info:
            fields["keys"] = info.pop("keys")
        info.update(action="operation", surface="computer", proposal={
            "version": 1, "surface": "computer", "id": info["callId"], "action": kind,
            "step": step - 1 if device_step is None else device_step,
            "args": json.dumps({"action": kind, **fields}), **(proposal or {}),
        })
    result = await host.answer("mcpServer/elicitation/request", {
        "mode": "form", "threadId": thread, "turnId": turn, "serverName": "cua_repl",
        "requestedSchema": {"type": "object", "properties": {"allow": {"type": "boolean"}, "receipt": {"type": "string"}},
                            "required": ["allow", "receipt"]},
        "_meta": {"sky/authorization": info, **({"sky/review": review} if review else {})}, "message": "fixture", **(outer or {}),
    })
    if expected == "review":
        assert result == {"action": "accept", "content": {"allow": False, "receipt": "auto_review"}, "_meta": None}
        return
    content = {"allow": True, "receipt": ""} if expected == "accept" else None
    assert result == {"action": expected, "content": content, "_meta": None}


async def test_auto_review_requires_one_matching_verdict_per_write_and_keeps_sensitive_prompt():
    host = setup_host("decline", primary=True)
    host.context.permissions = preset_permissions("auto", approvals_reviewer="auto_review")
    await ask(host, scope="desktop", surface="computer", expected="review")
    await ask(host, scope="desktop", surface="computer", review="approved")
    await ask(host, "observe", 1, scope="desktop")
    await ask(host, "invoke", 2, scope="desktop", control="Open", expected="review")
    await ask(host, "invoke", 2, scope="desktop", control="Open", review="approved")
    host.elicitation.request_elicitation.assert_not_awaited()
    await ask(host, "invoke", 3, scope="desktop", control="Pay", expected="decline")
    host.elicitation.request_elicitation.assert_awaited_once()


@pytest.mark.parametrize("case", ["unsolicited", "denied", "changed", "revoke", "mode", "expired", "replay"])
async def test_auto_review_does_not_authorize_other_requests(case):
    host = setup_host()
    host.context.permissions = preset_permissions("auto", approvals_reviewer="auto_review")
    if case != "unsolicited":
        await ask(host, expected="review")
    if case == "revoke":
        host._sky.revoke(host.active_turn)
    if case == "mode":
        host.context.permissions = preset_permissions("auto")
    if case == "expired":
        info, message, _ = host._sky._review
        host._sky._review = info, message, 0
    if case == "replay":
        await ask(host, review="approved")
    await ask(host, review="declined" if case == "denied" else "approved",
              outer={"message": "changed"} if case == "changed" else None, expected="decline")
    await ask(host, "observe", 1, target="window", expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()


async def test_isolated_browser_prompt_distinguishes_site_access_from_network_access():
    host = setup_host("once", registered=False)
    host.bind_sky({"env": {"SKY_SURFACES": "browser", "SKY_BROWSER_LAUNCH": "isolated"}})
    await ask(host)
    request = host.elicitation.request_elicitation.await_args.args[0]
    assert "without direct network access" in request.message
    assert "Browser access is authorized separately" in request.message


async def test_primary_auto_binding_preserves_sensitive_confirmation():
    host = setup_host("once", primary=True)
    await ask(host, surface="computer", scope="desktop")
    await ask(host, "observe", 1, scope="desktop")
    await ask(host, "invoke", 2, scope="desktop", control="查看")
    await ask(host, "screenshot", 3, scope="desktop")
    host.elicitation.request_elicitation.assert_not_awaited()
    await ask(host, "invoke", 4, scope="desktop", control="支付")
    host.elicitation.request_elicitation.assert_awaited_once()


async def test_primary_requires_matching_host_and_restricted_cell():
    await ask(setup_host(), surface="computer", scope="desktop", expected="decline")
    host = setup_host(primary=True)
    await ask(host, expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()


@pytest.mark.parametrize("label", ["PayNow", "SendMessage", "DeleteAccount", "确认支付"])
async def test_primary_generated_risk_and_readbacks(label):
    host = setup_host("once", primary=True)
    await ask(host, surface="computer", scope="desktop")
    for step, action in enumerate(("verify_state", "window_state", "changes"), 1):
        await ask(host, action, step, scope="desktop")
    host.elicitation.request_elicitation.assert_not_awaited()
    await ask(host, "invoke", 4, scope="desktop", control=label)
    host.elicitation.request_elicitation.assert_awaited_once()


async def test_browser_image_in_primary_session_keeps_the_next_script_available():
    host = setup_host("origin", registered=False)
    host.bind_sky({"env": {"SKY_SURFACES": "computer,browser", "SKY_COMPUTER_SCOPE": "desktop"}})
    await ask(host, scope="desktop")
    await ask(host, "origin", 1, origin="https://example.com")
    await ask(host, "result", 2, scope="desktop", ok=True, text="")
    await ask(host, scope="desktop", callId="next")
    await ask(host, "result", 1, scope="desktop", callId="next", ok=True, text="42")


async def test_primary_cross_surface_shared_variables_need_host_consent():
    host = setup_host("decline", registered=False)
    host.bind_sky({"env": {"SKY_SURFACES": "computer,browser", "SKY_COMPUTER_SCOPE": "desktop"}})
    await ask(host, surface="computer", scope="desktop")
    await ask(host, "observe", 1, scope="desktop")
    await ask(host, "origin", 2, origin="https://example.com", expected="decline")
    host.elicitation.request_elicitation.assert_awaited_once()
    assert host.elicitation.request_elicitation.await_args.args[0].fields[0].choices == (("once", "Allow"),)


async def test_device_budget_survives_script_and_worker_reset_until_next_physical_turn():
    host = setup_host(primary=True)
    for call in ("first", "second"):
        await ask(host, surface="computer", scope="desktop", callId=call, session=call)
        for step in range(1, 5):
            await ask(host, "observe", step, scope="desktop", callId=call, session=call)
    host.active_turn = tuple(list(host.active_turn))
    await ask(host, surface="computer", scope="desktop", callId="third", session="third")
    await ask(host, "click", 1, scope="desktop", callId="third", session="third", expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()
    host.active_turn = ("thread", "another")
    await ask(host, surface="computer", scope="desktop")
    await ask(host, "observe", 1, scope="desktop")


async def test_end_turn_retires_pending_prompt_and_blocks_late_results():
    host = setup_host()
    assert not host.sky_used
    ready = asyncio.Event()

    async def wait_for_answer(*args):
        ready.set()
        await asyncio.Event().wait()

    host.elicitation.request_elicitation.side_effect = wait_for_answer
    async with asyncio.timeout(3):
        pending = asyncio.create_task(ask(host, expected="cancel"))
        await ready.wait()
        assert host.sky_used
        host.end_turn()
        host.end_turn()
        await pending
    host.active_turn = ("thread", "turn")
    await ask(host, callId="late", expected="decline")
    host.elicitation.request_elicitation.assert_awaited_once()


@pytest.mark.parametrize("proposal", [
    {"version": True}, {"step": True}, {"step": 1}, {"id": "foreign"}, {"surface": "browser"},
    {"action": "observe"}, {"args": '{"op":"listWindows"}'},
    {"args": '{"action":"click","action":"list_windows"}'}, {"args": '{"action":"list_windows","extra":true}'},
])
async def test_invalid_device_proposal_fails_before_prompt(proposal):
    host = setup_host("list")
    await ask(host)
    await ask(host, "list_windows", 1, proposal=proposal, expected="decline")
    host.elicitation.request_elicitation.assert_awaited_once()


async def test_system_permission_recheck_remains_interactive_with_a_turn_grant():
    host = setup_host("computer", "once", "once", "decline")
    await ask(host)
    await ask(host, "list_windows", 1)
    for step, action in enumerate(("permission_settings", "permission_recheck"), start=2):
        await ask(host, action, step, outer={"message": "Accessibility"})
        request = host.elicitation.request_elicitation.await_args.args[0]
        assert "macOS" in request.message and "Accessibility" in request.message
        assert list(dict(request.fields[0].choices)) == ["once"]
    await ask(host, "permission_recheck", 4, expected="decline")
    assert host.elicitation.request_elicitation.await_count == 4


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
    {"profile": "scoped"}, {"profile": None},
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
        assert not {"computer", "control", "app_control"}.intersection(dict(call.args[0].fields[0].choices))


async def test_listing_does_not_authorize_launch_system_changes_or_browser_execution():
    host = setup_host("list", "once", "once", "once", "decline", registered=False)
    host.bind_sky({"env": {"SKY_SURFACES": "computer,browser"}})
    await ask(host)
    await ask(host, "find_app", 1)
    await ask(host, "launch_app", 2, appId="editor")
    await ask(host, "request_input", 3)
    await ask(host, "browser", 4)
    await ask(host, "page_script", 5, origin="https://example.org", expected="decline")
    assert host.elicitation.request_elicitation.await_count == 5


def browser_host(*choices, preset="auto"):
    host = setup_host(*choices, preset=preset, registered=False)
    host.bind_sky({"env": {"SKY_SURFACES": "computer,browser"}})
    return host


@pytest.mark.parametrize("outer", [
    {"_meta": None}, {"_meta": {}}, {"_meta": {"other": 1}},
    {"_meta": {"agent_runtime_approval_kind": "mcp_tool_call", "tool_name": "js"}},
    {"mode": "url"}, {"message": " "},
    {"requestedSchema": {
        "type": "object", "required": ["allow"], "properties": {"allow": {"type": "boolean"}}, "unexpected": True,
    }},
])
async def test_bound_server_never_falls_back_to_plain_mcp_or_tool_approval(outer):
    host = setup_host("computer")
    await ask(host)
    await ask(host, "list_windows", 1, outer=outer, expected="decline")
    await ask(host, callId="next", expected="decline")
    host.elicitation.request_elicitation.assert_awaited_once()


@pytest.mark.parametrize("action, fields", [
    ("launch_app", {}), ("launch_app", {"appId": "  "}),
    ("observe", {"target": "win", "appId": None}), ("observe", {"target": "win", "appId": "x\nhidden"}),
    ("activate", {"target": "win", "appId": "a" * 513}), ("press_key", {"target": "win"}),
    ("press_key", {"target": "win", "keys": ["UP", True]}), ("move", {"target": "win", "control": "X"}),
    ("invoke", {"target": "win", "control": False}), ("list_windows", {"appId": "editor"}),
    ("origin", {}), ("download", {}), ("upload", {}), ("page_script", {}), ("page_script", {"origin": "about:blank"}),
    ("permission_settings", {"origin": "https://example.org"}), ("unknown", {}),
])
async def test_missing_identity_or_unexpected_operation_fields_revoke_cached_grants(action, fields):
    host = browser_host("computer")
    await ask(host)
    await ask(host, action, 1, expected="decline", **fields)
    await ask(host, callId="next", expected="decline")
    host.elicitation.request_elicitation.assert_awaited_once()


@pytest.mark.parametrize("origin", [
    "file:///tmp", "about:blank", "data:text/plain,hello", "https://example.org/",
    "https://example.org:443", "http://example.org:80", "https://user@example.org",
    "https://example.org:66000", "https://example.org?", "https://example.org#",
    "https://example.org\\evil", "https://Example.org", "https://example.org\n", "https://%65xample.org",
    "https://127.1", "https://0x7f000001", "https://127.000.000.001",
])
async def test_only_exact_canonical_web_origins_are_admitted(origin):
    host = browser_host(preset="full-access")
    await ask(host)
    await ask(host, "origin", 1, origin=origin, expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()


async def test_site_grants_match_scheme_host_and_port_for_one_worker_only():
    host = browser_host("scripts", "origin", "origin", "once", "origin", "origin", "scripts", "decline")
    await ask(host)
    site = "https://example.org"
    await ask(host, "origin", 1, origin=site)
    assert site in host.elicitation.request_elicitation.await_args.args[0].message
    await ask(host, "origin", 2, origin="http://example.org")
    await ask(host, "origin", 3, origin="https://example.org:8443")
    await ask(host, "origin", 4, origin="https://example.org:8443")
    await ask(host, "origin", 5, origin="https://sub.example.org")
    await ask(host, callId="two")
    await ask(host, "origin", 1, callId="two", origin=site)
    await ask(host, "origin", 2, callId="two", origin="https://example.org:8443")
    assert host.elicitation.request_elicitation.await_count == 6
    await ask(host, callId="three", session="new")
    await ask(host, "origin", 1, callId="three", session="new", origin=site, expected="decline")
    assert host.elicitation.request_elicitation.await_count == 8


@pytest.mark.parametrize("action", ["upload", "download", "page_script"])
async def test_site_never_confers_transfer_or_script_grants(action):
    host = browser_host("scripts", "origin", "once", "decline")
    await ask(host)
    site = "https://[::1]:8443"
    await ask(host, "origin", 1, origin=site)
    await ask(host, action, 2, origin=site)
    await ask(host, action, 3, origin=site, expected="decline")
    await ask(host, "origin", 4, origin=site, expected="decline")
    assert host.elicitation.request_elicitation.await_count == 4
    last = host.elicitation.request_elicitation.await_args.args[0]
    assert site in last.message and last.fields[0].choices == (("once", "Allow"),)


async def test_app_scope_needs_explicit_consent_and_is_bound_to_the_running_instance():
    host = setup_host("scripts", "read", "app_read", "app_capture", "app_control", "once")
    await ask(host)
    await ask(host, "observe", 1, target="first")
    await ask(host, "observe", 2, target="second")
    assert "editor" in host.elicitation.request_elicitation.await_args.args[0].message
    await ask(host, "observe", 3, target="third")
    await ask(host, "screenshot", 4, target="first")
    await ask(host, "screenshot", 5, target="second")
    await ask(host, "activate", 6, target="second")
    await ask(host, "invoke", 7, target="first", control="Next")
    assert host.elicitation.request_elicitation.await_count == 5
    await ask(host, "click", 8, target="third")
    assert host.elicitation.request_elicitation.await_count == 6


async def test_app_scope_survives_a_script_but_not_an_app_restart():
    host = setup_host("scripts", "app_control", "once", "decline")
    await ask(host)
    await ask(host, "observe", 1, target="first")
    await ask(host, callId="next")
    await ask(host, "observe", 1, callId="next", target="first")
    await ask(host, "launch_app", 2, callId="next", appId="editor")
    await ask(host, "observe", 3, callId="next", target="first", appId="restarted", expected="decline")
    assert host.elicitation.request_elicitation.await_count == 4


@pytest.mark.parametrize("call", [" " * 5, "bad\ncall", "x" * 129, "中" * 43])
async def test_invalid_call_identifier_never_reaches_approval(call):
    host = browser_host("once")
    await ask(host, callId=call, expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()


async def test_browser_read_only_rejects_input_even_after_site_approval():
    host = browser_host("scripts", "origin", preset="read-only")
    await ask(host)
    site = "https://example.org"
    await ask(host, "origin", 1, origin=site)
    await ask(host, "browser_input", 2, origin=site, expected="decline")
    assert host.elicitation.request_elicitation.await_count == 2


async def test_browser_read_grant_cannot_authorize_input_or_transfer():
    host = browser_host("scripts", "origin", "once", "once", "decline")
    await ask(host)
    site = "https://example.org"
    await ask(host, "origin", 1, origin=site)
    await ask(host, "browser_input", 2, origin=site)
    await ask(host, "browser_input", 3, origin=site)
    assert host.elicitation.request_elicitation.await_count == 4
    assert host.elicitation.request_elicitation.await_args.args[0].fields[0].choices == (("once", "Allow"),)
    await ask(host, "origin", 4, origin=site)
    await ask(host, "upload", 5, origin=site, expected="decline")
    assert host.elicitation.request_elicitation.await_count == 5


async def test_reset_clears_app_grants_but_not_unrelated_site_grants():
    host = browser_host("scripts", "app_control", "origin", "decline")
    await ask(host)
    await ask(host, "observe", 1, target="win")
    await ask(host, "origin", 2, origin="https://example.org")
    await ask(host, "reset", 3, device_step=1)
    await ask(host, "origin", 4, origin="https://example.org")
    await ask(host, "observe", 5, target="win", device_step=2, expected="decline")
    assert host.elicitation.request_elicitation.await_count == 4


@pytest.mark.parametrize("action", ["browser_input", "upload", "download", "page_script"])
@pytest.mark.parametrize("preset", ["read-only", "full-access"])
async def test_site_actions_cannot_run_without_explicit_approval(action, preset):
    host = browser_host("scripts", preset=preset)
    await ask(host)
    await ask(host, action, 1, origin="https://example.org", expected="decline")
    assert host.elicitation.request_elicitation.await_count == (1 if preset == "read-only" else 0)


@pytest.mark.parametrize("failure, expected", [
    (TimeoutError(), "cancel"), (RuntimeError(), "cancel"), (None, "decline"), (approval("unknown"), "decline"),
])
async def test_unavailable_or_malformed_confirmation_blocks_further_scripts(failure, expected):
    host = setup_host()
    host.elicitation.request_elicitation.side_effect = [failure]
    await ask(host, expected=expected)
    await ask(host, callId="next", expected="decline")
    host.elicitation.request_elicitation.assert_awaited_once()


async def test_concurrent_malformed_request_invalidates_pending_answer():
    host = setup_host()
    ready = asyncio.Event()
    resume = asyncio.Event()

    async def pending(_):
        ready.set()
        await resume.wait()
        return approval("computer")

    host.elicitation.request_elicitation.side_effect = pending
    task = asyncio.create_task(ask(host, expected="cancel"))
    await ready.wait()
    await ask(host, callId="concurrent", outer={"_meta": None}, expected="decline")
    resume.set()
    await task
    await ask(host, callId="next", expected="decline")
    host.elicitation.request_elicitation.assert_awaited_once()


@pytest.mark.parametrize("name", ["Photo Editor", "Photo\u00a0Editor", "图像\u3000编辑器", "😀" * 128])
async def test_primary_application_name_preserves_internal_spaces(name):
    host = setup_host(primary=True)
    await ask(host, surface="computer", scope="desktop")
    args = json.dumps({"action": "find_app", "name": name})
    await ask(host, "find_app", 1, scope="desktop", proposal={"args": args})
    host.elicitation.request_elicitation.assert_not_awaited()


@pytest.mark.parametrize("name", [
    "Photo\u00a0", "\u3000编辑器", "A\u200bB", "A\u2028B", "A\x00B", "A:B", "A/B", "A\\B", "😀" * 129,
])
async def test_primary_invalid_application_name_never_reaches_dialog(name):
    host = setup_host(primary=True)
    await ask(host, surface="computer", scope="desktop")
    args = json.dumps({"action": "find_app", "name": name})
    await ask(host, "find_app", 1, scope="desktop", proposal={"args": args}, expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()


async def test_primary_step_limit_precedes_sensitive_confirmation():
    host = setup_host("once", primary=True)
    await ask(host, surface="computer", scope="desktop")
    for step in range(1, 9):
        await ask(host, "observe", step, scope="desktop")
    await ask(host, "invoke", 9, control="支付", scope="desktop", expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()


async def test_lifecycle_result_and_reset_are_bound_to_one_call():
    host = setup_host("scripts", "scripts")
    await ask(host)
    await ask(host, "result", 1, ok=True, text="42")
    await ask(host, "reset", callId="clear")
    await ask(host, "result", 1, callId="clear", ok=True, text="Session reset")
    await ask(host, callId="next", session="new")
    assert host.elicitation.request_elicitation.await_count == 2
    await ask(host, "result", 1, callId="next", session="new", ok=True, text="")
    await ask(host, "result", 2, callId="next", session="new", ok=True, text="", expected="decline")


@pytest.mark.parametrize("bad", [{"code": "other"}, {"timeoutMs": True}, {"surface": "browser"}, {"code": ""}])
async def test_script_requires_matching_code_and_target(bad):
    await ask(setup_host(preset="full-access"), expected="decline", **bad)


async def test_primary_image_requires_a_matching_capture():
    host = setup_host(primary=True)
    await ask(host, scope="desktop")
    await ask(host, "screenshot", 1, scope="desktop")
    await ask(host, "result", 2, scope="desktop", ok=True, text="", jpeg="/9j/2Q==")
    await ask(host, scope="desktop", callId="plain")
    await ask(host, "result", 1, scope="desktop", callId="plain", ok=True, text="", jpeg="/9j/2Q==", expected="decline")
    host.elicitation.request_elicitation.assert_not_awaited()
