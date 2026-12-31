import asyncio
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from agent.adapters.protocol.native_callbacks import HostCallbacks
from agent.application.approvals.coordinator import ApprovalCoordinator
from agent.application.approvals.factory import build_approval_request
from agent.application.approvals.legacy import (
    DomainApprovalCoordinator,
    domain_action_from_request,
)
from agent.domain.mcp_elicitation import ElicitationResponse
from agent.stores.approvals.facts import InMemoryApprovalFactStore
from agent.stores.approvals.grants import InMemorySessionGrantStore
from tests.agent.application.approvals.test_elicitation_queue import InputInteraction
from protocol.eidos import client as native_api
from protocol.schema import eidos as api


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
@pytest.mark.parametrize("change", [
    {"isSecret": True},
    {"isOther": "true"},
    {"question": "\x1b[1m"},
    {"options": [{"label": "A"}, {"label": "A"}]},
    {"options": [{"label": "A", "description": 1}]},
    {"options": [{"label": "a" * 2500 + "\x1b" + "z" * 2500}]},
    {"options": [{"label": "A", "description": "a" * 2500 + "\u202e" + "z" * 2500}]},
])
async def test_kernel_questions_reject_unsupported_input_before_display(kernel_form, change):
    host, _ = kernel_form
    question = {"id": "choice", "question": "Select", **change}
    result = await host.answer("item/tool/requestUserInput", {"itemId": "ask", "questions": [question]})
    assert result == {"answers": {}}
    host.elicitation.request_elicitation.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(("flags", "expected"), [
    ({}, True),
    ({"isBlocking": False, "autoResolutionMs": None}, False),
    ({"isBlocking": True, "autoResolutionMs": 1}, True),
])
async def test_kernel_questions_use_blocking_flag_and_keep_answer_sources(kernel_form, flags, expected):
    host, _ = kernel_form
    choice = {"question": "Choose", "isOther": True, "options": [{"label": "A"}]}
    questions = [
        {**choice, "id": "preset"}, {**choice, "id": "other"}, {**choice, "id": "empty"},
        {"id": "details", "question": "Explain"}, {"id": "skip", "question": "Skipped"},
    ]
    handler = host.elicitation.request_elicitation
    handler.return_value = ElicitationResponse(
        "accept", (("preset", "A"), ("other", "A"), ("empty", ""), ("details", "  第一行\n第二行  ")),
        notes=(("preset", "  staging  "),), other_answers=("other", "empty"),
    )
    result = await host.answer("item/tool/requestUserInput", {"itemId": "ask", "questions": questions, **flags})
    assert handler.await_args.args[0].is_blocking is expected
    assert result == {"answers": {
        "preset": {"answers": ["A", "user_note: staging"]},
        "other": {"answers": ["None of the above", "user_note: A"]},
        "empty": {"answers": ["None of the above"]},
        "details": {"answers": ["user_note: 第一行\n第二行"]},
        "skip": {"answers": []},
    }}


@pytest.mark.anyio
async def test_kernel_questions_reject_invalid_blocking_flag_before_display(kernel_form):
    host, _ = kernel_form
    result = await host.answer("item/tool/requestUserInput", {
        "itemId": "ask", "questions": [{"id": "q", "question": "Continue?"}], "isBlocking": "false",
    })
    assert result == {"answers": {}}
    host.elicitation.request_elicitation.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("response", [
    ElicitationResponse("accept", (("choice", "unmarked"),)),
    ElicitationResponse("accept", (("choice", "A"),), other_answers=("choice", "choice")),
    ElicitationResponse("accept", (("choice", "A"),), other_answers=("unknown",)),
    ElicitationResponse("accept", (("choice", "A"),), (("choice", "note"),), ("choice",)),
    ElicitationResponse("accept", (("choice", "x" * 4097),), other_answers=("choice",)),
    ElicitationResponse("accept", (("text", "A"),), other_answers=("text",)),
    ElicitationResponse("accept", (("fixed", "A"),), other_answers=("fixed",)),
])
async def test_kernel_questions_reject_invalid_other_answer_source(kernel_form, response):
    host, _ = kernel_form
    host.elicitation.request_elicitation.return_value = response
    result = await host.answer("item/tool/requestUserInput", {
        "itemId": "ask", "questions": [
            {"id": "choice", "question": "Choose", "isOther": True, "options": [{"label": "A"}, {"label": "x" * 4097}]},
            {"id": "text", "question": "Explain", "isOther": True},
            {"id": "fixed", "question": "Choose", "options": [{"label": "A"}]},
        ],
    })
    assert result == {"answers": {}}


@pytest.mark.anyio
async def test_kernel_questions_keep_long_choice_identity_separate_from_display_and_notes(kernel_form):
    host, _ = kernel_form
    shared = "a" * 4096
    labels = (shared + "甲", shared + "乙")
    questions = [
        {"id": "target", "question": "Choose", "isOther": True, "options": [
            {"label": label, "description": "d" * 4096 + "!"} for label in labels
        ]},
        {"id": "region", "question": "Select", "options": [{"label": "North"}]},
    ]
    handler = host.elicitation.request_elicitation
    handler.return_value = ElicitationResponse(
        "accept", (("target", labels[1]), ("region", "North")), (("target", "verify"),),
    )
    result = await host.answer("item/tool/requestUserInput", {"itemId": "ask", "questions": questions})
    field = handler.await_args.args[0].fields[0]
    assert field.max_length == 4096
    assert tuple(value for value, _ in field.choices) == labels
    for value, display in field.choices:
        assert len(display) <= 4096 and "…" in display and display.endswith(value[-1])
        detail = dict(field.choice_descriptions)[value]
        assert len(detail) <= 4096 and "…" in detail and detail.endswith("!")
    assert result == {"answers": {
        "target": {"answers": [labels[1], "user_note: verify"]},
        "region": {"answers": ["North"]},
    }}


@pytest.mark.anyio
@pytest.mark.parametrize("invalid_note", [False, True])
async def test_long_preset_does_not_expand_the_free_form_or_note_budget(kernel_form, invalid_note):
    host, _ = kernel_form
    label = "a" * 4097
    question = {"id": "target", "question": "Choose", "isOther": True, "options": [{"label": label}]}
    handler = host.elicitation.request_elicitation
    handler.return_value = ElicitationResponse(
        "accept", (("target", label if invalid_note else "b" * 4097),),
        (("target", label),) if invalid_note else (),
    )
    result = await host.answer("item/tool/requestUserInput", {"itemId": "ask", "questions": [question]})
    handler.assert_awaited_once()
    assert result == {"answers": {}}


@pytest.mark.anyio
@pytest.mark.parametrize("response", [
    ElicitationResponse("cancel"),
    ElicitationResponse("decline"),
    ElicitationResponse("accept", (("choice", "other"),)),
    ElicitationResponse("accept", (("unknown", "A"),)),
    ElicitationResponse("accept", notes=(("choice", "Missing answer"),)),
    ElicitationResponse("accept", (("choice", "A"),), (("choice", "First"), ("choice", "Second"))),
    ElicitationResponse("accept", (("choice", "A"),), (("choice", "x" * 4097),)),
    ElicitationResponse("cancel", notes=(("choice", "Must not be sent"),)),
])
async def test_kernel_questions_do_not_submit_cancelled_or_invalid_input(kernel_form, response):
    host, _ = kernel_form
    question = {"id": "choice", "question": "Select", "options": [{"label": "A"}], "isOther": False}
    host.elicitation.request_elicitation.return_value = response
    result = await host.answer("item/tool/requestUserInput", {"itemId": "ask", "questions": [question]})
    assert result == {"answers": {}}


@pytest.mark.anyio
@pytest.mark.parametrize("mode", [
    "submitted", "auto", "cancel", "decline", "invalid", "mcp", "deadline",
])
async def test_only_valid_question_results_schedule_a_local_echo(kernel_form, mode):
    host, params = kernel_form
    sent = Mock()
    method = "mcpServer/elicitation/request"
    if mode == "mcp":
        response = ElicitationResponse("accept", (("count", 2),), on_sent=sent)
        expected = {"action": "decline", "content": None, "_meta": None}
    else:
        method = "item/tool/requestUserInput"
        params = {"itemId": "ask", "questions": [{"id": "q", "question": "What?"}], "isBlocking": mode != "auto"}
        expected = {"answers": {}}
        if mode in ("auto", "cancel", "decline"):
            response = ElicitationResponse("cancel" if mode == "cancel" else "decline", on_sent=sent)
        else:
            response = ElicitationResponse("accept", (("bad" if mode == "invalid" else "q", "yes"),), on_sent=sent)
            if mode == "submitted":
                expected = {"answers": {"q": {"answers": ["user_note: yes"]}}}

    async def answer(request):
        if mode == "deadline":
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                pass
        return response

    host.elicitation.request_elicitation.side_effect = answer
    client = native_api.EidosClient(native_api.EidosConfig(), handler=host.answer)
    client.interactions.enabled = {"userInput", "approvals"}
    client.connection.send = AsyncMock()
    try:
        with patch("agent.adapters.protocol.native_callbacks.HOST_CALLBACK_TIMEOUT_SEC", 0 if mode == "deadline" else 3):
            client._incoming(method, params, 7)
            await client.interactions.tasks[7][1]
        client.connection.send.assert_awaited_once_with({"id": 7, "result": expected})
        assert sent.call_count == int(mode in ("submitted", "auto"))
    finally:
        await client.close()


@pytest.mark.anyio
async def test_question_timeout_withdraws_presentation_and_releases_queue(kernel_form):
    host, _ = kernel_form
    presenter = InputInteraction()
    queue = ApprovalCoordinator(presenter)
    host.elicitation = queue
    params = {"itemId": "ask", "questions": [{"id": "target", "question": "Select"}]}
    try:
        with patch("agent.adapters.protocol.native_callbacks.HOST_CALLBACK_TIMEOUT_SEC", 0.1):
            result = await host.answer("item/tool/requestUserInput", params)
        assert result == {"answers": {}}
        await asyncio.wait_for(presenter.ended.wait(), 1)
        assert presenter.decisions["host-turn-ask"].cancelled()
        assert queue.snapshot.unresolved_count == 0
    finally:
        await queue.close()


@pytest.mark.anyio
@pytest.mark.parametrize(("method", "denied"), [
    ("item/permissions/requestApproval", {"permissions": {}, "scope": "turn"}),
    ("item/commandExecution/requestApproval", {"decision": "cancel"}),
    ("item/fileChange/requestApproval", {"decision": "cancel"}),
    ("mcpServer/elicitation/request", {"action": "cancel", "content": None, "_meta": None}),
    ("item/tool/call", {"success": False}),
])
async def test_callback_deadline_cannot_publish_late_success(kernel_form, method, denied):
    host, _ = kernel_form

    async def delayed(*args):
        try:
            await asyncio.sleep(0)
        except asyncio.CancelledError:
            return {"success": True}
        raise AssertionError("expected deadline")

    with (
        patch("agent.adapters.protocol.native_callbacks.HOST_CALLBACK_TIMEOUT_SEC", 0),
        patch.object(HostCallbacks, "_dispatch", delayed),
    ):
        result = await host.answer(method, {})
    assert all(result[key] == value for key, value in denied.items())
    if method == "item/tool/call":
        assert "timed out" in result["contentItems"][0]["text"]


@pytest.mark.anyio
@pytest.mark.parametrize(("decision", "source", "reason", "expected"), [
    ("cancel", "user", "batch_cancelled", "interrupted"),
    ("decline", "policy", "closed", "interrupted"),
    ("cancel", "policy", "presentation_failed", "interrupted"),
    ("decline", "policy", "policy", "non_interactive"),
])
async def test_mcp_tool_approval_never_attributes_other_cancellations_to_user(kernel_form, decision, source, reason, expected):
    host, params = kernel_form
    host.elicitation = None
    host.context.permissions = SimpleNamespace(approval_policy="on-request")
    ask = AsyncMock(return_value=SimpleNamespace(decision=decision, source=source, reason=reason))
    host.context.approval_coordinator = SimpleNamespace(request_outcome=ask)
    params.update(requestedSchema={"type": "object", "properties": {}}, _meta={
        "agent_runtime_approval_kind": "mcp_tool_call", "tool_name": "publish", "persist": ["session", "always"],
    })
    result = await host.answer("mcpServer/elicitation/request", params)
    assert result == {
        "action": "cancel", "content": None, "_meta": {"agent_runtime_approval_cancellation_reason": expected},
    }
    assert ask.await_args.args[0]["available_decisions"] == ["accept", "acceptForSession", "acceptAndRemember", "decline", "cancel"]


@pytest.mark.anyio
@pytest.mark.parametrize("offered,decision,expected", [
    (["session", "always"], "acceptForSession", "session"),
    ("always", "acceptAndRemember", "always"),
    (["session"], "acceptAndRemember", None),
    (None, "acceptForSession", None),
])
async def test_mcp_persist_only_echoes_explicit_offered_scope(kernel_form, offered, decision, expected):
    host, params = kernel_form
    host.context.permissions = SimpleNamespace(approval_policy="on-request")
    ask = AsyncMock(return_value=SimpleNamespace(decision=decision, source="user", reason="user"))
    host.context.approval_coordinator = SimpleNamespace(request_outcome=ask)
    params.update(requestedSchema={"type": "object", "properties": {}}, _meta={
        "agent_runtime_approval_kind": "mcp_tool_call", "tool_name": "publish", "persist": offered,
    })
    answer = await host.answer("mcpServer/elicitation/request", params)
    if expected:
        assert answer == {"action": "accept", "content": {}, "_meta": {"persist": expected}}
    else:
        assert answer["action"] == "decline"
        assert decision not in ask.await_args.args[0]["available_decisions"]


@pytest.mark.anyio
async def test_mcp_approval_deadline_is_an_interruption(kernel_form):
    async def pending(_):
        await asyncio.Event().wait()

    host, params = kernel_form
    host.context.permissions = SimpleNamespace(approval_policy="on-request")
    host.context.approval_coordinator = SimpleNamespace(request_outcome=pending)
    params.update(requestedSchema={"type": "object", "properties": {}}, _meta={
        "agent_runtime_approval_kind": "mcp_tool_call", "tool_name": "publish",
    })
    with patch("agent.adapters.protocol.native_callbacks.HOST_CALLBACK_TIMEOUT_SEC", 0):
        result = await host.answer("mcpServer/elicitation/request", params)
    assert result == {
        "action": "cancel", "content": None, "_meta": {"agent_runtime_approval_cancellation_reason": "interrupted"},
    }


@pytest.mark.anyio
@pytest.mark.parametrize(("response", "action", "content"), [
    (ElicitationResponse("accept", (("count", 2),)), "accept", {"count": 2}),
    (ElicitationResponse("accept", (("count", 2),), (("count", "Not for MCP"),)), "decline", None),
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
async def test_mcp_enum_still_respects_the_schema_length_limit(kernel_form):
    host, params = kernel_form
    params["requestedSchema"] = {
        "type": "object", "properties": {"region": {"type": "string", "enum": ["North"], "maxLength": 4}},
    }
    handler = host.elicitation.request_elicitation
    handler.return_value = ElicitationResponse("accept", (("region", "North"),))
    result = await host.answer("mcpServer/elicitation/request", params)
    handler.assert_awaited_once()
    assert result == {"action": "decline", "content": None, "_meta": None}


@pytest.mark.anyio
@pytest.mark.parametrize("change", [
    {"turnId": None}, {"threadId": "other"}, {"turnId": "other"},
    {"serverName": "docs\nother"}, {"mode": "url"}, {"mode": "openai/userVerification"},
    {"_meta": {"approval": True}},
    {"requestedSchema": {"type": "object", "properties": {"password": {"type": "string"}}}},
    {"requestedSchema": {"type": "object", "properties": {"region": {"type": "string", "enum": ["x" * 4097]}}}},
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
    coordinator = AsyncMock()
    coordinator.request_outcome.return_value = SimpleNamespace(decision="accept")
    host = HostCallbacks(SimpleNamespace(
        approval_coordinator=coordinator, permissions=SimpleNamespace(approval_policy="on-request"),
        sid="session", turn_id="key", cwd="/work",
    ), {}, {}, None)
    item = api.FileChangeThreadItem.model_validate({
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
    assert build_approval_request(approval).key.kind == "apply_patch"


@pytest.fixture
def kernel_approval():
    ui = AsyncMock()
    coordinator = DomainApprovalCoordinator(
        ui, fact_store=InMemoryApprovalFactStore(), grant_store=InMemorySessionGrantStore(),
    )
    context = SimpleNamespace(
        sid="session", turn_id="local-turn", cwd="/work", approval_coordinator=coordinator,
        permissions=SimpleNamespace(approval_policy="on-request"),
    )
    params = {
        "threadId": "thread", "turnId": "kernel-turn", "itemId": "op", "startedAtMs": 10,
        "kind": "command", "command": "echo ok", "cwd": "/work", "environmentId": "local",
    }
    return HostCallbacks(context, {}, {}, None), ui.request_outcome, params


@pytest.mark.anyio
async def test_native_child_approval_checks_parent_and_live_turn(kernel_approval):
    from agent.adapters.protocol.native_sessions import NativeConnection

    host, prompt, params = kernel_approval
    host.active_turn = ("parent", "parent-turn")
    params["availableDecisions"] = ["accept", "decline"]
    connection = NativeConnection(native_api.EidosConfig(), {}, host=host)
    connection.client = AsyncMock()
    child = SimpleNamespace(id="thread", parent_thread_id="other", agent_nickname="Test", agent_role=None)
    connection.client.thread_read.return_value = SimpleNamespace(thread=child)
    turn = SimpleNamespace(id="kernel-turn", status=SimpleNamespace(value="completed"))
    connection.client.request.return_value = SimpleNamespace(data=[turn], next_cursor=None)
    method = "item/commandExecution/requestApproval"
    with pytest.raises(RuntimeError):
        await connection.answer(method, params)
    child.parent_thread_id = "parent"
    with pytest.raises(RuntimeError):
        await connection.answer(method, params)
    turn.status.value = "inProgress"
    with pytest.raises(RuntimeError):
        await connection.answer("item/tool/call", params)
    prompt.assert_not_awaited()
    prompt.return_value = SimpleNamespace(decision="decline")
    assert await connection.answer(method, params) == {"decision": "decline"}
    assert prompt.await_args.args[0]["agent_id"] == child.id
    assert prompt.await_args.args[0]["agent_type"] == "Test"
    assert host.active_turn == ("parent", "parent-turn")


@pytest.mark.anyio
async def test_same_operation_prompted_per_callback_and_only_kernel_reuses_grants(kernel_approval):
    host, prompt, params = kernel_approval
    params["availableDecisions"] = ["accept", "acceptForSession", "decline"]
    prompt.side_effect = [SimpleNamespace(decision="acceptForSession"), SimpleNamespace(decision="decline")]
    method = "item/commandExecution/requestApproval"
    assert await host.answer(method, params) == {"decision": "acceptForSession"}
    assert await host.answer(method, params) == {"decision": "acceptForSession"}
    retry = {**params, "approvalId": "retry"}
    assert await host.answer(method, retry) == {"decision": "decline"}
    assert prompt.await_count == 2
    first, second = [build_approval_request(call.args[0]) for call in prompt.await_args_list]
    assert first.key.request_id != second.key.request_id
    assert first.key.approval_id == first.key.call_id == second.key.call_id == "op"
    identity = domain_action_from_request(second).identity
    assert (identity.session_id, identity.run_id, identity.approval_id) == ("session", "local-turn", "retry")


@pytest.mark.anyio
@pytest.mark.parametrize(("params_delta", "kind", "decisions"), [
    ({}, "command", ("accept", "cancel")),
    ({"kind": "writeStdin", "approvalId": "stdin", "availableDecisions": ["accept", "decline"]},
     "write_stdin", ("accept", "decline")),
    ({"kind": "humanCommand", "availableDecisions": ["decline", "accept"]},
     "command", ("decline", "accept")),
    ({"additionalPermissions": {"network": {"enabled": True}}}, "command", ("accept", "cancel")),
])
async def test_kernel_command_decisions_never_widen(kernel_approval, params_delta, kind, decisions):
    host, prompt, params = kernel_approval
    prompt.return_value = SimpleNamespace(decision="acceptForSession")
    result = await host.answer("item/commandExecution/requestApproval", {**params, **params_delta})
    assert result == {"decision": "decline" if "decline" in decisions else "cancel"}
    request = build_approval_request(prompt.await_args.args[0])
    assert request.key.kind == kind
    assert request.decisions == decisions
    if "additionalPermissions" in params_delta:
        assert request.presentation.additional_permissions == params_delta["additionalPermissions"]


@pytest.mark.anyio
@pytest.mark.parametrize("from_available", [True, False])
async def test_kernel_execpolicy_amendment_round_trip(kernel_approval, from_available):
    host, prompt, params = kernel_approval
    decision = "acceptWithExecpolicyAmendment"
    rule = {decision: {"execpolicy_amendment": ["echo", "ok"]}}
    if from_available:
        params["availableDecisions"] = ["accept", rule, "cancel"]
    else:
        params["proposedExecpolicyAmendment"] = ["echo", "ok"]
    prompt.return_value = SimpleNamespace(decision=decision)
    assert await host.answer("item/commandExecution/requestApproval", params) == {"decision": rule}
    request = build_approval_request(prompt.await_args.args[0])
    assert request.presentation.amendment.command_prefix == ("echo", "ok")
    assert request.decisions == ("accept", decision, "cancel")


@pytest.mark.anyio
async def test_kernel_network_amendment_shows_exact_target(kernel_approval):
    host, prompt, params = kernel_approval
    decision = "applyNetworkPolicyAmendment"
    rule = {"host": "docs.test", "action": "allow"}
    params.update(
        networkApprovalContext={"host": "docs.test", "protocol": "socks5Tcp"},
        proposedNetworkPolicyAmendments=[{**rule, "action": "deny"}, rule],
    )
    prompt.return_value = SimpleNamespace(decision=decision)
    assert await host.answer("item/commandExecution/requestApproval", params) == {
        "decision": {decision: {"network_policy_amendment": rule}},
    }
    request = build_approval_request(prompt.await_args.args[0])
    assert request.presentation.network_target == "socks5_tcp://docs.test"
    assert request.decisions == ("accept", "acceptForSession", decision, "cancel")


@pytest.mark.anyio
async def test_kernel_network_deny_keeps_wire_shape_and_replays_as_deny(kernel_approval):
    host, prompt, params = kernel_approval
    name = "applyNetworkPolicyAmendment"
    options = [
        {name: {"network_policy_amendment": {"host": "docs.test", "action": action}}}
        for action in ("allow", "deny")
    ]
    params.update(
        networkApprovalContext={"host": "docs.test", "protocol": "https"},
        availableDecisions=["accept", *options, "cancel"],
    )
    prompt.return_value = SimpleNamespace(decision="denyWithNetworkPolicyAmendment")
    for _ in range(2):
        result = await host.answer("item/commandExecution/requestApproval", params)
        assert result == {"decision": options[1]}
    prompt.assert_awaited_once()
    request = build_approval_request(prompt.await_args.args[0])
    assert request.decisions == ("accept", name, "denyWithNetworkPolicyAmendment", "cancel")


@pytest.mark.anyio
@pytest.mark.parametrize("change", [
    {"approvalId": " "}, {"kind": "unknown"}, {"availableDecisions": []},
    {"availableDecisions": [{"acceptWithExecpolicyAmendment": {"execpolicy_amendment": []}}]},
    {"availableDecisions": ["unknown"]}, {"additionalPermissions": {"unsupported": True}},
    {"networkApprovalContext": {"host": "docs.test", "protocol": "unknown"}},
    {"networkApprovalContext": {"host": "docs.test", "protocol": "https"},
     "availableDecisions": [{"applyNetworkPolicyAmendment": {
         "network_policy_amendment": {"host": "other.test", "action": "allow"},
     }}]},
])
async def test_kernel_malformed_or_unsupported_approvals_fail_closed(kernel_approval, change):
    host, prompt, params = kernel_approval
    result = await host.answer("item/commandExecution/requestApproval", {**params, **change})
    assert result == {"decision": "decline"}
    prompt.assert_not_awaited()
