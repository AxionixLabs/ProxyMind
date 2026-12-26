# -*- coding: utf-8 -*-

import httpx
import pytest
from unittest.mock import AsyncMock

from protocol.client import tools
from protocol.client import effects
from protocol.schema.tool_approval import ToolApprovalAck


def _install_client(monkeypatch, response, captured) -> None:
    class ClientStub:
        def __init__(self, *, timeout) -> None:
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return response

        async def get(self, url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return response

    monkeypatch.setattr(tools.httpx, "AsyncClient", ClientStub)
    monkeypatch.setattr(
        tools.service_endpoints,
        "endpoint",
        lambda path: f"https://example.test{path}",
    )
    monkeypatch.setattr(
        tools,
        "build_service_headers",
        lambda: {"authorization": "test"},
    )


def _response(status_code, body):
    return httpx.Response(
        status_code,
        json=body,
        request=httpx.Request("POST", "https://example.test/v1/tools/approvals"),
    )


def _result_envelope(
    *,
    tool: str = "test_tool",
    ok: bool = True,
    args: dict | None = None,
    text: str = "ready",
    data: dict | None = None,
) -> dict:
    """构造严格的客户端工具结果信封。"""
    return {
        "ok": ok,
        "tool": tool,
        "source": "client",
        "args": {} if args is None else args,
        "text": text,
        "attachments": [],
        "data": {} if data is None else data,
    }


def test_tool_result_error_classifies_transient_http_status() -> None:
    response = httpx.Response(
        503,
        text="upstream temporarily unavailable",
        request=httpx.Request("POST", "https://example.test/v1/tools/results"),
    )

    error = tools.parse_tool_result_error(response)

    assert error.code == "tool_result_http_error"
    assert error.status_code == 503
    assert error.retryable


@pytest.mark.anyio
async def test_oversized_result_is_rejected_before_http_without_mutation(monkeypatch):
    post = AsyncMock()
    monkeypatch.setattr(tools, "post_json_reliably", post)
    result = _result_envelope(text="x" * (2 * 1024 * 1024))
    with pytest.raises(tools.ToolResultRequestError) as failure:
        await tools.post_tool_result("cid", "sid", "call", "test_tool", True, result)
    assert failure.value.code == "tool_result_metadata_too_large"
    assert failure.value.retryable is False
    assert len(result["text"]) == 2 * 1024 * 1024
    post.assert_not_awaited()


def test_validation_error_shows_safe_server_reason():
    error = tools.parse_tool_result_error(_response(422, {"details": {
        "code": "request_validation", "message": "request validation failed", "retryable": False,
        "errors": [{"loc": ["body", "result"], "msg": "tool_result_too_large at result: 99 bytes, limit 10 bytes"}],
    }}))
    assert "99 bytes, limit 10 bytes" in str(error)
    assert error.retryable is False


@pytest.mark.parametrize("status_code", (409, 422, 500, 503))
@pytest.mark.parametrize("retryable", (False, True))
def test_tool_result_error_respects_explicit_retry_decision(status_code, retryable):
    error = tools.parse_tool_result_error(_response(status_code, {
        "details": {"code": "repository_database_failure", "retryable": retryable},
    }))
    assert error.retryable is retryable


@pytest.mark.parametrize("tool", ("shell_command", "exec_command", "write_stdin"))
def test_command_output_projection_preserves_local_evidence_and_replay(tool):
    raw = "中文\x00😀\r\n"
    result = _result_envelope(tool=tool, text=raw, data={
        "stdout": raw, "stderr": raw, "output": raw,
        "output_lines": [{"stream": "stdout", "text": raw}],
        "exit_code": 0,
    })
    options = dict(cid="cid", sid="sid", call_id="call", name=tool, ok=True)
    payload = tools.build_tool_result_payload(**options, result=result)
    assert result["data"]["stdout"] == raw
    assert payload["result"]["text"] == "[Tool output: NUL represented as ␀]\n中文␀😀\r\n"
    assert payload["result"]["data"]["stdout"] == "中文␀😀\r\n"
    assert payload["result"]["data"]["output_lines"][0]["text"] == "中文␀😀\r\n"
    assert payload == tools.build_tool_result_payload(**options, result=payload["result"])
    assert tools.normalize_tool_result_payload({
        **payload, "result": result,
    }) == payload


@pytest.mark.anyio
async def test_effect_reconciliation_shares_projection_and_permanent_error_decision(monkeypatch):
    captured = {}
    _install_client(monkeypatch, _response(503, {
        "details": {"code": "repository_database_failure", "retryable": False},
    }), captured)
    payload = tools.build_tool_result_payload(
        cid="cid", sid="sid", call_id="call", name="shell_command", ok=True,
        result=_result_envelope(tool="shell_command", text="中文\x00😀", data={"stdout": "中文\x00😀"}),
    )
    with pytest.raises(tools.ToolResultRequestError) as error:
        await effects.post_effect_reconciliation(
            effect_id="effect-test", request_id="reconcile-test", resolution="committed",
            result_payload=payload,
        )
    assert error.value.retryable is False
    assert captured["json"]["result_payload"] == payload
    assert captured["json"]["result_payload"]["result"]["data"]["stdout"] == "中文␀😀"


@pytest.mark.parametrize("data", ({"path": "bad\x00path"}, {"nested": ["\ud800"]}, {"bad\x00key": 1}))
@pytest.mark.anyio
async def test_tool_output_does_not_rewrite_structured_data(data):
    with pytest.raises(ValueError, match="unsupported text character"):
        await tools.post_tool_result(
            cid="cid", sid="sid", call_id="call", name="shell_command", ok=True,
            result=_result_envelope(tool="shell_command", data=data),
        )


def _install_snapshot_client(monkeypatch, response, captured) -> None:
    class ClientStub:
        def __init__(self, *, timeout) -> None:
            captured["timeout"] = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return response

    monkeypatch.setattr(tools.httpx, "AsyncClient", ClientStub)
    monkeypatch.setattr(
        tools.service_endpoints,
        "endpoint",
        lambda path: f"https://example.test{path}",
    )
    monkeypatch.setattr(
        tools,
        "build_service_headers",
        lambda: {"authorization": "test"},
    )


@pytest.mark.anyio
async def test_approval_snapshot_request_parses_pending_record(monkeypatch) -> None:
    captured = {}
    _install_snapshot_client(monkeypatch, httpx.Response(
        200,
        json={
            "ok": True,
            "data": {
                "cid": "cid_1",
                "sid": "sid_1",
                "turn_id": "turn_001",
                "turn_status": "waiting_approval",
                "terminal": None,
                "last_event_seq": 8,
                "approvals": [{
                    "type": "tool.approval_required",
                    "approval_id": "approval_1",
                    "turn_id": "turn_001",
                    "call_id": "call_1",
                    "kind": "command",
                    "started_at_ms": 42,
                    "environment_id": "workspace-write",
                    "command": ["echo", "ready"],
                    "cwd": ".",
                    "cwd_raw": ".",
                    "reason": "需要执行命令",
                    "tty": False,
                    "sandbox_permissions": "use_default",
                    "additional_permissions": None,
                    "proposed_execpolicy_amendment": None,
                    "parsed_cmd": [],
                    "available_decisions": ["accept", "decline", "cancel"],
                    "status": "pending",
                    "ack": None,
                }],
            },
        },
        request=httpx.Request("POST", "https://example.test/v1/turns/approval-snapshot"),
    ), captured)

    snapshot = await tools.reconcile_tool_approval_snapshot(
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
        timeout=3.0,
    )

    assert snapshot.cid == "cid_1"
    assert snapshot.terminal is None
    assert snapshot.last_event_seq == 8
    assert snapshot.approvals[0].status == "pending"
    assert snapshot.approvals[0].approval_id == "approval_1"
    assert captured["url"] == "https://example.test/v1/turns/approval-snapshot"
    assert captured["json"] == {
        "cid": "cid_1",
        "sid": "sid_1",
        "turn_id": "turn_001",
    }
    assert captured["timeout"] == 3.0


@pytest.mark.anyio
async def test_approval_snapshot_accepts_matching_terminal(monkeypatch) -> None:
    captured = {}
    _install_snapshot_client(monkeypatch, httpx.Response(
        200,
        json={
            "ok": True,
            "data": {
                "cid": "cid_1",
                "sid": "sid_1",
                "turn_id": "turn_001",
                "turn_status": "interrupted",
                "terminal": {
                    "type": "turn.completed",
                    "turn_id": "turn_001",
                    "status": "interrupted",
                    "error": None,
                    "last_event_seq": 8,
                    "completed_at": 12.5,
                },
                "last_event_seq": 8,
                "approvals": [],
            },
        },
        request=httpx.Request(
            "POST",
            "https://example.test/v1/turns/approval-snapshot",
        ),
    ), captured)

    snapshot = await tools.reconcile_tool_approval_snapshot(
        cid="cid_1",
        sid="sid_1",
        turn_id="turn_001",
    )

    assert snapshot.turn_status == "interrupted"
    assert snapshot.terminal is not None
    assert snapshot.terminal.status == "interrupted"
    assert snapshot.terminal.last_event_seq == 8


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("turn_status", "terminal"),
    (
        ("completed", None),
        (
            "waiting_approval",
            {
                "type": "turn.completed",
                "turn_id": "turn_001",
                "status": "completed",
                "error": None,
                "last_event_seq": 8,
                "completed_at": 12.5,
            },
        ),
    ),
)
async def test_approval_snapshot_rejects_terminal_state_mismatch(
    monkeypatch,
    turn_status,
    terminal,
) -> None:
    captured = {}
    _install_snapshot_client(monkeypatch, httpx.Response(
        200,
        json={
            "ok": True,
            "data": {
                "cid": "cid_1",
                "sid": "sid_1",
                "turn_id": "turn_001",
                "turn_status": turn_status,
                "terminal": terminal,
                "last_event_seq": 8,
                "approvals": [],
            },
        },
        request=httpx.Request(
            "POST",
            "https://example.test/v1/turns/approval-snapshot",
        ),
    ), captured)

    with pytest.raises(
        tools.ToolApprovalSnapshotRequestError,
        match="terminal",
    ) as raised:
        await tools.reconcile_tool_approval_snapshot(
            cid="cid_1",
            sid="sid_1",
            turn_id="turn_001",
        )

    assert raised.value.status_code == 200
    assert raised.value.retryable is False


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status_code", "retryable"),
    (
        (400, False),
        (429, True),
        (503, True),
    ),
)
async def test_approval_snapshot_classifies_http_failure(
    monkeypatch,
    status_code,
    retryable,
) -> None:
    captured = {}
    _install_snapshot_client(
        monkeypatch,
        httpx.Response(
            status_code,
            json={"detail": "unavailable"},
            request=httpx.Request(
                "POST",
                "https://example.test/v1/turns/approval-snapshot",
            ),
        ),
        captured,
    )

    with pytest.raises(tools.ToolApprovalSnapshotRequestError) as raised:
        await tools.reconcile_tool_approval_snapshot(
            cid="cid_1",
            sid="sid_1",
            turn_id="turn_001",
        )

    assert raised.value.status_code == status_code
    assert raised.value.retryable is retryable


@pytest.mark.anyio
async def test_tool_result_posts_strict_envelope_once(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "data": {
            "status": "matched",
            "delivered": True,
            "already_received": False,
            "request_id": "tool_result_request_1",
        },
    }), captured)

    result = _result_envelope(
        args={"command": "echo ready"},
        text="completed",
        data={"stdout": "ready\n", "stderr": "", "exit_code": 0},
    )
    await tools.post_tool_result(
        "cid_1",
        "sid_1",
        "call_1",
        "test_tool",
        True,
        result,
        additional_context=(" inspect policy ", "verify output"),
        request_id="tool_result_request_1",
    )

    assert captured["url"] == "https://example.test/v1/tools/results"
    assert captured["json"] == {
        "request_id": "tool_result_request_1",
        "cid": "cid_1",
        "sid": "sid_1",
        "call_id": "call_1",
        "name": "test_tool",
        "ok": True,
        "result": result,
        "additional_context": ["inspect policy", "verify output"],
    }


@pytest.mark.parametrize(
    ("result", "message"),
    (
        ({"ok": True, "text": "legacy"}, "missing fields"),
        (
            {**_result_envelope(), "stdout": "legacy"},
            "unknown fields: stdout",
        ),
        (
            _result_envelope(tool="different_tool"),
            "tool does not match request name",
        ),
        (
            _result_envelope(ok=False),
            "ok does not match request ok",
        ),
    ),
)
def test_tool_result_rejects_noncanonical_envelopes(result, message) -> None:
    with pytest.raises(ValueError, match=message):
        tools.build_tool_result_payload(
            cid="cid_1",
            sid="sid_1",
            call_id="call_1",
            name="test_tool",
            ok=True,
            result=result,
            request_id="tool_result_request_1",
        )


@pytest.mark.anyio
async def test_tool_result_accepts_idempotent_already_received_ack(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "data": {
            "status": "already_received",
            "delivered": True,
            "already_received": True,
            "request_id": "tool_result_request_1",
        },
    }), captured)

    acknowledgement = await tools.post_tool_result(
        "cid_1",
        "sid_1",
        "call_1",
        "test_tool",
        True,
        _result_envelope(),
        additional_context=("PostToolUse context",),
        request_id="tool_result_request_1",
    )

    assert acknowledgement["data"]["status"] == "already_received"
    assert captured["json"]["additional_context"] == ["PostToolUse context"]


@pytest.mark.anyio
async def test_tool_result_preserves_matching_failure_status(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "data": {
            "status": "matched",
            "delivered": True,
            "already_received": False,
            "request_id": "tool_result_9ddb978992517da2c728b8cf787020552b6f47fc",
        },
    }), captured)

    await tools.post_tool_result(
        "cid_1",
        "sid_1",
        "call_1",
        "test_tool",
        False,
        _result_envelope(
            ok=False,
            text="failed",
            data={"error": "failed"},
        ),
    )

    assert captured["json"]["ok"] is False
    assert captured["json"]["result"] == {
        "ok": False,
        "tool": "test_tool",
        "source": "client",
        "args": {},
        "text": "failed",
        "attachments": [],
        "data": {"error": "failed"},
    }


@pytest.mark.anyio
async def test_tool_result_rejects_invalid_request_id() -> None:
    with pytest.raises(ValueError, match="8-160 ASCII"):
        await tools.post_tool_result(
            "cid_1",
            "sid_1",
            "call_1",
            "test_tool",
            True,
            "ready",
            request_id="invalid request id",
        )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("completion_mode", "execution_deadline_at"),
    (
        ("interactive", None),
        ("execution", "2026-08-28T00:00:00Z"),
    ),
)
async def test_tool_result_status_uses_execution_deadline_contract(
    monkeypatch,
    completion_mode,
    execution_deadline_at,
) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "data": {
            "cid": "cid_1",
            "sid": "sid_1",
            "call_id": "call_1",
            "turn_id": "turn_1",
            "name": "test_tool",
            "tool_status": "waiting_result",
            "completion_mode": completion_mode,
            "turn_status": "waiting_tool",
            "result_received": False,
            "request_id": None,
            "completed_at": None,
            "execution_deadline_at": execution_deadline_at,
            "failure_reason": None,
            "effect_id": None,
            "effect_status": None,
            "reconciliation_required": False,
        },
    }), captured)

    status = await tools.get_tool_result_status(
        cid="cid_1",
        sid="sid_1",
        call_id="call_1",
        timeout=3.0,
        retry_delays=(0.0,),
    )

    assert status["execution_deadline_at"] == execution_deadline_at
    assert "expires_at" not in status
    assert captured["url"] == "https://example.test/v1/tools/results/status"
    assert captured["params"] == {
        "cid": "cid_1",
        "sid": "sid_1",
        "call_id": "call_1",
    }
    assert captured["timeout"] == 3.0


@pytest.mark.anyio
async def test_tool_result_status_rejects_legacy_expiry_field(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "data": {
            "cid": "cid_1",
            "sid": "sid_1",
            "call_id": "call_1",
            "tool_status": "waiting_result",
            "completion_mode": "interactive",
            "result_received": False,
            "expires_at": "2026-08-28T00:00:00Z",
        },
    }), captured)

    with pytest.raises(tools.ToolResultRequestError) as caught:
        await tools.get_tool_result_status(
            cid="cid_1",
            sid="sid_1",
            call_id="call_1",
            retry_delays=(0.0,),
        )

    assert caught.value.code == "tool_result_status_invalid"


@pytest.mark.anyio
async def test_tool_result_preserves_canonical_envelope_arguments(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "data": {
            "status": "matched",
            "delivered": True,
            "already_received": False,
            "request_id": "tool_result_9ddb978992517da2c728b8cf787020552b6f47fc",
        },
    }), captured)

    await tools.post_tool_result(
        "cid_1",
        "sid_1",
        "call_1",
        "js_repl",
        True,
        _result_envelope(
            tool="js_repl",
            args={"code": "6 * 7"},
            text="42",
            data={"output": "42", "target": "native_coding"},
        ),
    )

    assert captured["json"]["result"] == {
        "ok": True,
        "tool": "js_repl",
        "source": "client",
        "args": {"code": "6 * 7"},
        "text": "42",
        "attachments": [],
        "data": {"output": "42", "target": "native_coding"},
    }


@pytest.mark.anyio
async def test_tool_result_rejects_flat_business_fields() -> None:
    with pytest.raises(ValueError, match="unknown fields: stdout"):
        await tools.post_tool_result(
            "cid_1",
            "sid_1",
            "call_1",
            "shell_command",
            True,
            {
                **_result_envelope(tool="shell_command", text="done"),
                "stdout": "done",
            },
            request_id="tool_result_mixed_1",
        )


@pytest.mark.parametrize(
    "field",
    ("pending_cloud_sandbox", "sandbox_requests", "cloud_schema"),
)
def test_tool_result_rejects_removed_cloud_sandbox_handoff_fields(field) -> None:
    with pytest.raises(
        ValueError,
        match="removed cloud sandbox handoff fields",
    ):
        tools.build_tool_result_payload(
            cid="cid_1",
            sid="sid_1",
            call_id="call_1",
            name="shell_command",
            ok=True,
            result=_result_envelope(
                tool="shell_command",
                data={field: {}},
            ),
        )


@pytest.mark.anyio
async def test_amendment_approval_posts_id_and_parses_ack(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "request_id": "approval_request_1",
        "approval": {
            "type": "tool.approval_required",
            "approval_id": "approval_1",
            "call_id": "call_1",
            "turn_id": "turn_001",
            "kind": "command",
            "status": "resolved",
            "ack": {
                "kind": "command",
                "request_id": "approval_request_1",
                "decision": "acceptWithExecpolicyAmendment",
                "tool_status": "approved",
                "turn_status": "active",
                "additional_context": [],
                "reason": "",
                "execpolicy_amendment_id": "amendment_1",
            },
            "environment_id": "workspace-write",
            "command": ["echo", "ready"],
            "cwd": ".",
            "cwd_raw": ".",
            "reason": "",
            "tty": False,
            "sandbox_permissions": "use_default",
            "additional_permissions": None,
            "proposed_execpolicy_amendment": {
                "command": ["echo"],
            },
            "parsed_cmd": [],
            "available_decisions": [
                "accept", "acceptForSession",
                "acceptWithExecpolicyAmendment", "decline", "cancel",
            ],
            "started_at_ms": 42,
        },
    }), captured)

    ack = await tools.post_tool_approval(
        "cid_1",
        "sid_1",
        "call_1",
        "approval_1",
        "acceptWithExecpolicyAmendment",
        turn_id="turn_001",
        request_id="approval_request_1",
        execpolicy_amendment_id="amendment_1",
        timeout=4.0,
    )

    assert ack == ToolApprovalAck(
        request_id="approval_request_1",
        turn_id="turn_001",
        approval_id="approval_1",
        call_id="call_1",
        decision="acceptWithExecpolicyAmendment",
        tool_status="approved",
        turn_status="active",
    )
    assert captured["url"] == "https://example.test/v1/tools/approvals"
    assert captured["headers"] == {"authorization": "test"}
    assert captured["timeout"] == 4.0
    assert captured["json"] == {
        "request_id": "approval_request_1",
        "cid": "cid_1",
        "sid": "sid_1",
        "turn_id": "turn_001",
        "call_id": "call_1",
        "approval_id": "approval_1",
        "kind": "command",
        "decision": "acceptWithExecpolicyAmendment",
        "execpolicy_amendment_id": "amendment_1",
    }


@pytest.mark.anyio
async def test_network_approval_posts_action_fields_and_nested_ack(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "request_id": "request_network_1",
        "approval": {
            "type": "tool.approval_required",
            "approval_id": "approval_network_1",
            "call_id": "call_network_1",
            "turn_id": "turn_001",
            "kind": "network_access",
            "started_at_ms": 42,
            "environment_id": "workspace-write",
            "target": "https://api.example.com/v1",
            "host": "api.example.com",
            "protocol": "https",
            "port": 443,
            "command": ["curl", "https://api.example.com/v1"],
            "cwd": "D:/workspace",
            "cwd_raw": ".",
            "reason": "",
            "proposed_network_policy_amendment": {
                "host": "api.example.com",
                "action": "allow",
            },
            "available_decisions": [
                "accept", "applyNetworkPolicyAmendment", "decline", "cancel"
            ],
            "status": "resolved",
            "ack": {
                "kind": "network_access",
                "request_id": "request_network_1",
                "decision": "applyNetworkPolicyAmendment",
                "tool_status": "approved",
                "turn_status": "active",
                "additional_context": [],
                "target": "https://api.example.com/v1",
                "host": "api.example.com",
                "protocol": "https",
                "port": 443,
                "network_policy_amendment": {
                    "host": "api.example.com",
                    "action": "allow",
                },
                "reason": "",
            },
        },
    }), captured)

    permission_ack = await tools.post_tool_approval(
        "cid_1", "sid_1", "call_network_1", "approval_network_1",
        "applyNetworkPolicyAmendment",
        turn_id="turn_001",
        kind="network_access",
        approval={
            "target": "https://api.example.com/v1",
            "host": "api.example.com",
            "protocol": "https",
            "port": 443,
            "proposed_network_policy_amendment": {
                "host": "api.example.com",
                "action": "allow",
            },
        },
        request_id="request_network_1",
    )

    assert captured["json"]["kind"] == "network_access"
    assert captured["json"]["target"] == "https://api.example.com/v1"
    assert captured["json"]["network_policy_amendment"] == {
        "host": "api.example.com",
        "action": "allow",
    }


@pytest.mark.anyio
async def test_permission_and_mcp_approvals_post_action_fields(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "request_id": "request_permission_1",
        "approval": {
            "type": "tool.approval_required",
            "approval_id": "approval_permission_1",
            "call_id": "call_permission_1",
            "turn_id": "turn_001",
            "kind": "request_permissions",
            "started_at_ms": 42,
            "environment_id": None,
            "cwd": None,
            "reason": "",
            "permissions": {"network": {"enabled": True}},
            "available_decisions": [
                "grantForTurn", "grantForTurnWithStrictAutoReview",
                "grantForSession", "decline", "cancel",
            ],
            "status": "resolved",
            "ack": {
                "kind": "request_permissions",
                "request_id": "request_permission_1",
                "decision": "grantForTurnWithStrictAutoReview",
                "tool_status": "approved",
                "turn_status": "active",
                "additional_context": [],
                "scope": "turn",
                "permissions": {"network": {"enabled": True}},
                "strict_auto_review": True,
                "reason": "",
            },
        },
    }), captured)

    permission_ack = await tools.post_tool_approval(
        "cid_1", "sid_1", "call_permission_1", "approval_permission_1",
        "grantForTurnWithStrictAutoReview",
        turn_id="turn_001",
        kind="request_permissions",
        approval={"permissions": {"network": {"enabled": True}}},
        request_id="request_permission_1",
    )
    assert captured["json"]["scope"] == "turn"
    assert captured["json"]["strict_auto_review"] is True
    assert permission_ack.scope == "turn"
    assert permission_ack.permissions == {"network": {"enabled": True}}
    assert permission_ack.strict_auto_review is True

    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "request_id": "request_mcp_1",
        "approval": {
            "type": "tool.approval_required",
            "approval_id": "approval_mcp_1",
            "call_id": "call_mcp_1",
            "turn_id": "turn_001",
            "kind": "mcp_tool_call",
            "started_at_ms": 42,
            "server": "github",
            "tool_name": "create_issue",
            "arguments": {"title": "Bug"},
            "mcp_request_id": "mcp-request-1",
            "reason": "",
            "available_decisions": ["accept", "decline", "cancel"],
            "status": "resolved",
            "ack": {
                "kind": "mcp_tool_call",
                "request_id": "request_mcp_1",
                "decision": "accept",
                "tool_status": "approved",
                "turn_status": "active",
                "additional_context": [],
                "server": "github",
                "tool_name": "create_issue",
                "arguments": {"title": "Bug"},
                "mcp_request_id": "mcp-request-1",
                "reason": "",
            },
        },
    }), captured)
    await tools.post_tool_approval(
        "cid_1", "sid_1", "call_mcp_1", "approval_mcp_1", "accept",
        turn_id="turn_001",
        kind="mcp_tool_call",
        approval={
            "server": "github",
            "tool_name": "create_issue",
            "arguments": {"title": "Bug"},
            "mcp_request_id": "mcp-request-1",
        },
        request_id="request_mcp_1",
    )
    assert captured["json"]["kind"] == "mcp_tool_call"
    assert captured["json"]["mcp_request_id"] == "mcp-request-1"


@pytest.mark.anyio
async def test_mcp_duplicate_receipt_keeps_current_request_id_and_json_arguments(
    monkeypatch,
) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "request_id": "request_mcp_duplicate_1",
        "status": "duplicate",
        "approval": {
            "type": "tool.approval_required",
            "approval_id": "approval_mcp_duplicate",
            "call_id": "call_mcp_duplicate",
            "turn_id": "turn_001",
            "kind": "mcp_tool_call",
            "started_at_ms": 42,
            "server": "github",
            "tool_name": "list_repositories",
            "arguments": None,
            "mcp_request_id": "mcp-request-duplicate",
            "reason": "",
            "available_decisions": ["accept", "decline", "cancel"],
            "status": "resolved",
            "ack": {
                "kind": "mcp_tool_call",
                "request_id": "request_mcp_duplicate_1",
                "decision": "accept",
                "tool_status": "approved",
                "turn_status": "active",
                "additional_context": [],
                "server": "github",
                "tool_name": "list_repositories",
                "arguments": None,
                "mcp_request_id": "mcp-request-duplicate",
                "reason": "",
            },
        },
    }), captured)

    ack = await tools.post_tool_approval(
        "cid_1", "sid_1", "call_mcp_duplicate", "approval_mcp_duplicate", "accept",
        turn_id="turn_001",
        kind="mcp_tool_call",
        approval={
            "server": "github",
            "tool_name": "list_repositories",
            "arguments": None,
            "mcp_request_id": "mcp-request-duplicate",
        },
        request_id="request_mcp_duplicate_1",
    )

    assert ack.request_id == "request_mcp_duplicate_1"
    assert ack.arguments is None
    assert captured["json"]["arguments"] is None


@pytest.mark.anyio
@pytest.mark.parametrize(
    "kwargs",
    (
        {"decision": "acceptWithExecpolicyAmendment"},
        {"decision": "accept", "execpolicy_amendment_id": "amendment_1"},
        {"decision": "accept", "reason": "not allowed"},
        {"decision": "unknown"},
    ),
)
async def test_approval_request_rejects_invalid_decision_fields(kwargs) -> None:
    with pytest.raises(ValueError):
        await tools.post_tool_approval(
            "cid_1",
            "sid_1",
            "call_1",
            "approval_1",
            turn_id="turn_001",
            **kwargs,
        )


@pytest.mark.anyio
async def test_decline_request_allows_reason(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "request_id": "approval_request_2",
        "approval": {
            "type": "tool.approval_required",
            "approval_id": "approval_1",
            "call_id": "call_1",
            "turn_id": "turn_001",
            "kind": "command",
            "status": "resolved",
            "ack": {
                "kind": "command",
                "request_id": "approval_request_2",
                "decision": "decline",
                "tool_status": "declined",
                "turn_status": "active",
                "additional_context": ["Use the safe wrapper."],
                "reason": "user denied",
            },
            "environment_id": "workspace-write",
            "command": ["echo", "ready"],
            "cwd": ".",
            "cwd_raw": ".",
            "reason": "user denied",
            "tty": False,
            "sandbox_permissions": "use_default",
            "additional_permissions": None,
            "proposed_execpolicy_amendment": None,
            "parsed_cmd": [],
            "available_decisions": ["accept", "decline", "cancel"],
            "started_at_ms": 42,
        },
    }), captured)

    await tools.post_tool_approval(
        "cid_1",
        "sid_1",
        "call_1",
        "approval_1",
        "decline",
        turn_id="turn_001",
        request_id="approval_request_2",
        approval={
            "reason": "user denied",
            "justification": "legacy duplicate",
        },
        reason="user denied",
        additional_context=("Use the safe wrapper.",),
    )

    assert captured["json"]["reason"] == "user denied"
    assert "justification" not in captured["json"]
    assert captured["json"]["additional_context"] == ["Use the safe wrapper."]
    assert "execpolicy_amendment_id" not in captured["json"]


@pytest.mark.anyio
async def test_not_pending_response_raises_request_error(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(404, {
        "error": "FATAL",
        "details": {
            "code": "approval_not_pending",
            "message": "approval expired",
        },
        "type": "BizError",
        "trace_id": "trace_approval_not_pending",
    }), captured)

    with pytest.raises(tools.ToolApprovalRequestError, match="^approval expired$"):
        await tools.post_tool_approval(
            "cid_1",
            "sid_1",
            "call_1",
            "approval_1",
            "decline",
            turn_id="turn_001",
        )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("code", "message"),
    (
        ("request_id_conflict", "request identity was reused"),
        ("approval_decision_conflict", "decision conflicts with prior response"),
    ),
)
async def test_conflict_response_preserves_stable_error_code(
    monkeypatch,
    code: str,
    message: str,
) -> None:
    captured = {}
    _install_client(monkeypatch, _response(409, {
        "error": "FATAL",
        "details": {
            "code": code,
            "message": message,
        },
        "type": "BizError",
        "trace_id": "trace_approval_conflict",
    }), captured)

    with pytest.raises(tools.ToolApprovalRequestError) as caught:
        await tools.post_tool_approval(
            "cid_1",
            "sid_1",
            "call_1",
            "approval_1",
            "decline",
            turn_id="turn_001",
        )

    assert caught.value.code == code
    assert caught.value.status_code == 409
    assert str(caught.value) == message


@pytest.mark.anyio
async def test_approval_ack_rejects_mismatched_coordinates(monkeypatch) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "request_id": "approval_request_3",
        "approval": {
            "type": "tool.approval_required",
            "turn_id": "turn_other",
            "approval_id": "approval_1",
            "call_id": "call_1",
            "kind": "command",
            "status": "resolved",
            "ack": {
                "kind": "command",
                "request_id": "approval_request_3",
                "decision": "decline",
                "tool_status": "declined",
                "turn_status": "active",
                "additional_context": [],
            },
        },
    }), captured)

    with pytest.raises(tools.ToolApprovalRequestError) as caught:
        await tools.post_tool_approval(
            "cid_1",
            "sid_1",
            "call_1",
            "approval_1",
            "decline",
            turn_id="turn_001",
        )

    assert caught.value.code == "approval_ack_mismatch"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool_status", "turn_status"),
    [
        ("completed", "active"),
        ("approved", "completed"),
    ],
)
async def test_approval_ack_rejects_invalid_lifecycle_status(
    monkeypatch,
    tool_status,
    turn_status,
) -> None:
    captured = {}
    _install_client(monkeypatch, _response(200, {
        "ok": True,
        "request_id": "approval_request_1",
        "approval": {
            "type": "tool.approval_required",
            "turn_id": "turn_001",
            "approval_id": "approval_1",
            "call_id": "call_1",
            "kind": "command",
            "status": "resolved",
            "ack": {
                "kind": "command",
                "request_id": "approval_request_1",
                "decision": "accept",
                "tool_status": tool_status,
                "turn_status": turn_status,
                "additional_context": [],
            },
        },
    }), captured)

    with pytest.raises(tools.ToolApprovalRequestError) as caught:
        await tools.post_tool_approval(
            "cid_1",
            "sid_1",
            "call_1",
            "approval_1",
            "accept",
            turn_id="turn_001",
            request_id="approval_request_1",
        )

    assert caught.value.code == "approval_ack_invalid"
