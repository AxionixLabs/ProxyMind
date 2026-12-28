# -*- coding: utf-8 -*-

from agent.application.turns.run_result import RunResult


def test_run_result_maps_status_to_exit_code() -> None:
    assert RunResult(status="completed").exit_code == 0
    assert RunResult(status="failed", error="failed").exit_code == 1
    assert RunResult(status="incomplete").exit_code == 1
    assert RunResult(status="interrupted").exit_code == 1
    assert RunResult(status="reconciliation_required").exit_code == 1


def test_run_result_preserves_nested_usage_and_terminal_metadata() -> None:
    usage = {"input_tokens": 4, "cache": {"read_tokens": 2}}
    result = RunResult(
        status="incomplete",
        usage=usage,
        response_id="msg_1",
        model="claude-test",
        route="messages",
        request_id="req_1",
        service_tier="standard",
        stop_reason="max_tokens",
        reason="max_output_tokens",
        can_continue=True,
    )
    usage["cache"]["read_tokens"] = 99
    dumped = result.to_dict()
    dumped["usage"]["cache"]["read_tokens"] = 100

    assert result.usage["cache"] == {"read_tokens": 2}
    assert dumped["response_id"] == "msg_1"
    assert dumped["route"] == "messages"
    assert dumped["stop_reason"] == "max_tokens"
    assert dumped["reason"] == "max_output_tokens"
    assert dumped["can_continue"] is True


def test_run_result_serializes_named_error_details_without_aliasing() -> None:
    details = {"status_code": 503, "transport": {"attempt": 2}}
    result = RunResult(
        status="failed",
        error="service unavailable",
        error_code="model_transport_http_error",
        error_details=details,
    )
    details["transport"]["attempt"] = 9
    dumped = result.to_dict()
    dumped["error_details"]["transport"]["attempt"] = 7

    assert result.error_details == {
        "status_code": 503,
        "transport": {"attempt": 2},
    }
    assert dumped["error_code"] == "model_transport_http_error"
    assert dumped["error_details"] == {
        "status_code": 503,
        "transport": {"attempt": 7},
    }
