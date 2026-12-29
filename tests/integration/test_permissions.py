# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent.application.tools.context import ToolHandlerContext
from agent.application.approvals.policy import (
    approval_decisions,
    approval_decision_label,
    approval_prompt,
    approval_reason,
)
from agent.application.tools.processes import process_tools
from agent.application.turns.context import (
    AgentContext,
    TurnContext,
)
from agent.domain.policies import (
    PermissionSettings,
    permission_label,
    preset_permissions,
    resolve_permissions,
)
from metadata import const


def _client_runtime(
    permissions: PermissionSettings,
) -> ToolHandlerContext:
    turn_context = TurnContext.create(
        agent=AgentContext.root("sid_test"),
        cid="cid_test",
        sid="sid_test",
        source="test",
        pref_config={},
        cwd=".",
        permissions=permissions,
    )
    return ToolHandlerContext(
        session=SimpleNamespace(),
        turn_context=turn_context,
        pref_config={},
        call_id="call_test",
    )


def _coding_stub() -> SimpleNamespace:
    result = {
        "ok": True,
        "text": "done",
        "attachments": [],
        "data": {},
        "logs": [],
    }
    return SimpleNamespace(
        root=".",
        agent_id="root",
        shell_command=AsyncMock(return_value=result),
        exec_command=AsyncMock(return_value=result),
        write_stdin=AsyncMock(return_value=result),
    )


@pytest.mark.anyio
async def test_review_uses_native_commands_with_read_only_context() -> None:
    coding = _coding_stub()
    definitions = {tool.name: tool for tool in process_tools(coding)}
    assert {"exec_command", "write_stdin"} <= definitions.keys()
    assert not {"read_file", "read_repository"}.intersection(definitions)


    runtime = _client_runtime(PermissionSettings(
        sandbox_mode="read-only",
        approval_policy="never",
    ))
    started = await definitions["exec_command"].handler(
        {"command": "git diff"},
        runtime,
    )
    assert started.ok
    assert coding.exec_command.await_args.kwargs["sandbox_mode"] == "read-only"
    polled = await definitions["write_stdin"].handler(
        {"session_id": "exec_review_01", "stdin": ""},
        runtime,
    )
    assert polled.ok
    assert coding.write_stdin.await_args.kwargs["session_id"] == "exec_review_01"


@pytest.mark.parametrize(
    ("preset", "settings", "label"),
    [
        ("read-only", PermissionSettings("read-only", "on-request"), "Read Only"),
        (
            "auto",
            PermissionSettings("workspace-write", "on-request"),
            "Ask for approval",
        ),
        (
            "full-access",
            PermissionSettings("danger-full-access", "never"),
            "Full Access",
        ),
    ],
)
def test_permission_presets_map_both_policy_axes(
    preset,
    settings,
    label,
) -> None:
    actual = preset_permissions(preset)

    assert actual == settings
    assert actual.preset == preset
    assert permission_label(actual) == label


def test_permission_defaults_follow_entry_type() -> None:
    assert resolve_permissions({}, interactive=True) == (
        PermissionSettings("workspace-write", "on-request")
    )
    assert resolve_permissions({}, interactive=False) == (
        PermissionSettings("read-only", "never")
    )
    assert resolve_permissions(
        {"sandbox_mode": "read-only", "approval_policy": "never"},
        interactive=True,
    ) == PermissionSettings("read-only", "never")
    assert resolve_permissions(
        {"network_access": "enabled"},
        interactive=True,
    ).network_access == "enabled"


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("tool_name", "canonical", "arguments"),
    [
        (
            "shell_command",
            {
                "command": "echo canonical",
                "cwd": ".",
                "timeout_sec": 60,
                "output_encoding": "auto",
            },
            {"command": "echo untrusted"},
        ),
        (
            "exec_command",
            {
                "command": "echo canonical",
                "cwd": ".",
                "yield_time_ms": 1000,
                "max_output_chars": 24000,
                "timeout_sec": 1800,
                "idle_timeout_sec": 300,
            },
            {"command": "echo untrusted"},
        ),
        (
            "write_stdin",
            {
                "session_id": "exec_test",
                "stdin": "canonical\n",
                "wait_ms": 1000,
                "max_output_chars": 12000,
                "control": "none",
            },
            {"session_id": "exec_test", "stdin": "untrusted\n"},
        ),
    ],
)
async def test_native_shell_handler_accepts_client_arguments_without_remote_grant(
    tool_name,
    canonical,
    arguments,
) -> None:
    coding = _coding_stub()
    tool = next(item for item in process_tools(coding) if item.name == tool_name)
    runtime = _client_runtime(preset_permissions("full-access"))

    result = await tool.handler(arguments, runtime)

    assert result.ok is True
    assert result.args == arguments
    getattr(coding, tool_name).assert_awaited_once()


def test_justification_is_only_exposed_by_process_start_tools() -> None:
    schemas = {
        tool.name: tool.input_schema
        for tool in process_tools(_coding_stub())
    }

    assert "justification" in schemas["shell_command"]["properties"]
    assert "justification" in schemas["exec_command"]["properties"]
    assert "justification" not in schemas["write_stdin"]["properties"]
    assert "apply_patch" not in schemas


@pytest.mark.anyio
@pytest.mark.parametrize("tool_name", ("shell_command", "exec_command"))
@pytest.mark.parametrize("permissions", (
    preset_permissions("full-access"),
    preset_permissions("auto"),
    preset_permissions("read-only"),
))
@pytest.mark.parametrize("sandbox_permissions", (None, "use_default", "require_escalated"))
@pytest.mark.parametrize("justification", ("", "需要运行诊断命令"))
async def test_command_justification_is_not_passed_to_native_executor(
    tool_name: str,
    permissions: PermissionSettings,
    sandbox_permissions: str | None,
    justification: str,
) -> None:
    coding = _coding_stub()
    tool = next(item for item in process_tools(coding) if item.name == tool_name)
    runtime = _client_runtime(permissions)
    expected_arguments = {"command": "echo ready"}
    if sandbox_permissions is not None:
        expected_arguments["sandbox_permissions"] = sandbox_permissions
    arguments = {
        **expected_arguments,
        "justification": justification,
    }

    result = await tool.handler(arguments, runtime)

    assert result.ok is True
    assert result.args == expected_arguments
    native_arguments = getattr(coding, tool_name).await_args.kwargs
    assert "justification" not in native_arguments
    assert native_arguments["sandbox_mode"] == permissions.sandbox_mode
    assert native_arguments.get("sandbox_permissions") == sandbox_permissions
    assert arguments == {**expected_arguments, "justification": justification}


@pytest.mark.anyio
@pytest.mark.parametrize("tool_name", ("shell_command", "exec_command"))
@pytest.mark.parametrize(
    ("sandbox_permissions", "additional_permissions", "detail"),
    [
        ("invalid", None, "sandbox_permissions must be"),
        ("use_default", {}, "additional permissions require with_additional_permissions"),
        ("require_escalated", {}, "additional permissions require with_additional_permissions"),
        ("with_additional_permissions", None, "additional permissions are required"),
    ],
)
async def test_full_access_justification_preserves_permission_argument_validation(
    tool_name: str,
    sandbox_permissions: str,
    additional_permissions: dict[str, str] | None,
    detail: str,
) -> None:
    coding = _coding_stub()
    tool = next(
        item for item in process_tools(coding, exec_permission_approvals_enabled=True)
        if item.name == tool_name
    )
    result = await tool.handler(
        {
            "command": "echo ready",
            "sandbox_permissions": sandbox_permissions,
            "additional_permissions": additional_permissions,
            "justification": "需要运行诊断命令",
        },
        _client_runtime(preset_permissions("full-access")),
    )

    assert result.ok is False
    assert result.data["reason"] == "sandbox_permissions_invalid"
    assert detail in result.data["detail"]
    getattr(coding, tool_name).assert_not_awaited()


@pytest.mark.anyio
async def test_exec_command_tty_reaches_native_executor_after_policy() -> None:
    coding = _coding_stub()
    tool = next(item for item in process_tools(coding) if item.name == "exec_command")
    runtime = _client_runtime(preset_permissions("full-access"))

    result = await tool.handler(
        {
            "command": "python -i",
            "tty": True,
            "terminal_rows": 31,
            "terminal_columns": 101,
        },
        runtime,
    )

    assert result.ok is True
    native_arguments = coding.exec_command.await_args.kwargs
    assert native_arguments["tty"] is True
    assert native_arguments["terminal_rows"] == 31
    assert native_arguments["terminal_columns"] == 101


def test_approval_card_presentation_is_owned_by_client() -> None:
    approval = {
        "tool": "shell_command",
        "prompt": "server prompt",
        "show_timer": False,
        "decision_labels": {"accept": "server label"},
    }

    assert approval_prompt(approval) == "Would you like to run the following command?"
    assert approval_decision_label("accept") == "Yes, proceed"
    assert approval_decision_label(
        "acceptForSession"
    ) == "Yes, for this session"
    assert approval_decision_label("decline") == "No, continue without it"
    assert approval_decision_label("cancel") == (
        f"No, and tell {const.APP_DESC} what to do differently"
    )
    assert approval_decisions() == [
        "accept", "acceptForSession", "decline"
    ]


def test_approval_uses_amendment_as_second_visible_option() -> None:
    approval = {
        "proposed_execpolicy_amendment": {
            "id": "amendment_1",
            "command_prefix": ["git", "clone"],
            "display": "git clone",
        },
    }

    assert approval_decisions(approval) == [
        "accept", "acceptWithExecpolicyAmendment", "decline"
    ]
    assert approval_decision_label(
        "acceptWithExecpolicyAmendment",
        approval,
    ) == (
        "Yes, and don't ask again for commands that start with `git clone`"
    )


def test_server_available_decisions_are_authoritative() -> None:
    assert approval_decisions({
        "available_decisions": ["accept", "decline"],
    }) == ["accept", "decline"]


def test_server_amendment_option_requires_matching_proposal() -> None:
    assert approval_decisions({
        "available_decisions": [
            "accept",
            "acceptWithExecpolicyAmendment",
            "decline",
        ],
    }) == ["accept", "decline"]


@pytest.mark.parametrize(
    "proposal",
    (
        None,
        {},
        {"id": "amendment_1", "command_prefix": [], "display": "git clone"},
        {"id": "", "command_prefix": ["git", "clone"], "display": "git clone"},
        {"id": "amendment_1", "command_prefix": ["git", "clone"], "display": ""},
    ),
)
def test_invalid_amendment_keeps_session_option(proposal) -> None:
    approval = {"proposed_execpolicy_amendment": proposal}

    assert approval_decisions(approval) == [
        "accept", "acceptForSession", "decline"
    ]


def test_approval_reason_uses_retry_then_approval_then_justification() -> None:
    assert approval_reason({
        "retry_reason": "retry",
        "approval_reason": "policy",
        "justification": "user",
    }) == "retry"
    assert approval_reason({
        "approval_reason": "policy",
        "justification": "user",
    }) == "policy"
    assert approval_reason({"reason": "policy"}) == "policy"
    assert approval_reason({"justification": "user"}) == "user"
