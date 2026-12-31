# -*- coding: utf-8 -*-

"""验证 TUI 审批状态、键盘决策和展示同步。

这些场景共享同一审批状态机，维持整体可保证输入与展示断言处于同一序列。
"""

import asyncio

import pytest
from prompt_toolkit.keys import Keys
from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth

from frontends.terminal.capabilities import (
    TerminalCapabilities,
    TerminalTheme,
)
from frontends.terminal.color_support import (
    TerminalColorLevel,
    TerminalColorSupport,
)
from frontends.terminal.identity import (
    TerminalIdentity,
    TerminalKind,
)
from frontends.tui.core.approval_render import (
    TUI_APPROVAL_STYLE,
    approval_command_pager_lines,
    approval_pager_title,
    tui_approval_content_lines,
)
from frontends.tui.core.keymap import TuiRuntimeKeymap
from frontends.tui.core.runtime import TuiRuntime
from agent.application.approvals.coordinator import ApprovalCoordinator
from frontends.tui.core.styles import build_tui_application_style


def test_approval_command_pager_preserves_argv_and_highlighting() -> None:
    lines = approval_command_pager_lines({
        "tool": "exec_command",
        "arguments": {
            "command": ["pwsh", "-Command", "Get-Date"],
        },
    })

    text = "".join(value for line in lines for _style, value in line)
    assert text == "pwsh -Command Get-Date"
    assert any(
        style == "class:approval-command-head"
        for line in lines
        for style, _value in line
    )


def test_patch_approval_pager_uses_patch_body() -> None:
    lines = approval_command_pager_lines({
        "tool": "apply_patch",
        "patch": "*** Begin Patch\n+new line",
    })

    assert [
        "".join(value for _style, value in line)
        for line in lines
    ] == ["*** Begin Patch", "+new line"]


def test_permissions_approval_card_uses_native_fields_and_rule_color() -> None:
    approval = {
        "kind": "request_permissions",
        "approval_id": "approval-permissions",
        "call_id": "call-permissions",
        "environment_id": "workspace-write",
        "reason": "需要读取构建目录",
        "permissions": {
            "network": {"enabled": True},
            "file_system": {
                    "entries": [{"path": "D:/workspace/out", "access": "read"}]
            },
        },
        "available_decisions": [
            "grantForTurn",
            "grantForTurnWithStrictAutoReview",
            "grantForSession",
            "decline",
        ],
    }
    lines = tui_approval_content_lines(
        list(approval["available_decisions"]),
        approval=approval,
        width=120,
    )
    text = "\n".join(
        "".join(value for _style, value in line)
        for line in lines
    )
    assert "Would you like to grant these permissions?" in text
    assert "Environment: workspace-write" in text
    assert "Reason: 需要读取构建目录" in text
    assert "Permission rule:" in text
    assert any(
        style == "class:approval-permission-rule"
        for line in lines
        for style, _value in line
    )
    assert TUI_APPROVAL_STYLE.get_attrs_for_style_str(
        "class:approval-permission-value"
    ).bold


def test_approval_footer_uses_runtime_keymap_labels() -> None:
    keymap = TuiRuntimeKeymap.from_config({
        "tui": {
            "keymap": {
                "approval": {
                    "accept_selected": "f18",
                    "decline": "f19",
                },
            },
        },
    })
    lines = tui_approval_content_lines(
        ["accept", "decline"],
        approval={
            "kind": "mcp_tool_call",
            "approval_id": "approval-keymap",
            "call_id": "call-keymap",
            "server": "test",
            "tool_name": "read",
            "available_decisions": ["accept", "decline"],
        },
        width=100,
        keymap=keymap.approval,
    )

    text = "\n".join(_line_texts(lines))
    assert "f18 to submit" in text
    assert "Press enter" not in text


def test_network_approval_card_uses_target_row_and_network_colors() -> None:
    lines = tui_approval_content_lines(
        ["accept", "acceptForSession", "applyNetworkPolicyAmendment", "decline"],
        approval={
            "kind": "network_access",
            "approval_id": "approval-network",
            "call_id": "call-network",
            "host": "api.example.com",
            "protocol": "https",
            "port": 443,
            "command": ["curl", "https://api.example.com/v1"],
        },
        width=100,
    )

    text = "\n".join(_line_texts(lines))
    assert "Network target: https://api.example.com:443" in text
    target_line = next(
        line for line in lines
        if any(value == "https://api.example.com:443" for _style, value in line)
    )
    assert target_line[0] == ("class:approval-network", "Network target: ")
    assert target_line[1] == (
        "class:approval-network-host",
        "https://api.example.com:443",
    )
    assert TUI_APPROVAL_STYLE.get_attrs_for_style_str(
        "class:approval-network-host"
    ).color == ""


@pytest.mark.parametrize("width,height", [(16, 6), (28, 9), (48, 12)])
def test_long_permission_path_keeps_access_filename_and_details(width, height):
    path = "/private/" + "workspace/" * 12 + "验收.txt"
    approval = {"kind": "request_permissions", "permissions": {
        "file_system": {"entries": [{"access": "read", "path": path}]},
    }}
    assert approval_pager_title(approval) == "A C C E S S"
    assert path in "".join(_line_texts(approval_command_pager_lines(approval)))
    decisions = ["grantForTurn", "grantForTurnWithStrictAutoReview", "grantForSession", "decline"]
    for selected in range(len(decisions)):
        rows = _line_texts(tui_approval_content_lines(
            decisions, approval=approval, width=width, max_height=height, selected_index=selected,
        ))
        assert len(rows) <= height and all(get_cwidth(row) <= width for row in rows)
        assert all(part in "".join(rows) for part in ("read", "验收.txt", "ctrl+a", f"› {selected + 1}."))


def test_permission_target_precedes_long_reason_when_height_is_limited():
    approval = {
        "kind": "request_permissions", "permissions": {"network": {"enabled": True}},
        "environment_id": "local", "reason": "本次请求仅用于审批卡展示检查。" * 10,
    }
    decisions = ["grantForTurn", "grantForTurnWithStrictAutoReview", "grantForSession", "decline"]
    rows = _line_texts(tui_approval_content_lines(decisions, approval=approval, width=48, max_height=15))
    assert len(rows) <= 15 and any("network" in row for row in rows)


@pytest.mark.parametrize("width,height", [(16, 6), (28, 9), (36, 11)])
def test_compact_permissions_distinguish_turn_review_and_session(width, height):
    decisions = ["grantForTurn", "grantForTurnWithStrictAutoReview", "grantForSession", "decline", "cancel"]
    approval = {"kind": "request_permissions", "permissions": {"network": {"enabled": True}}}
    layouts = []
    for selected in range(len(decisions)):
        rows = _line_texts(tui_approval_content_lines(
            decisions, approval=approval, width=width, max_height=height, selected_index=selected,
        ))
        assert len(rows) <= height and all(get_cwidth(row) <= width for row in rows)
        assert any(row.startswith(f"› {selected + 1}.") for row in rows)
        assert any("network" in row for row in rows)
        assert all(any(scope in row.lower() for row in rows) for scope in ("turn", "strict", "session"))
        layouts.append([row.replace("›", " ") for row in rows])
    assert all(rows == layouts[0] for rows in layouts)


@pytest.mark.parametrize("height", [1, 3, 5, 6, 9])
def test_short_network_card_follows_highlight_without_hiding_the_last_choice(height):
    decisions = ["accept", "acceptForSession", "applyNetworkPolicyAmendment", "decline", "cancel"]
    approval = {"kind": "network_access", "host": "api.example.com", "protocol": "https", "port": 443}
    for selected in range(len(decisions)):
        rows = _line_texts(tui_approval_content_lines(
            decisions, approval=approval, width=16, max_height=height, selected_index=selected,
        ))
        assert len(rows) <= height and all(get_cwidth(row) <= 16 for row in rows)
        assert [row for row in rows if row.startswith("›")] == [
            f"› {selected + 1}. {('Allow once', 'Session', 'Always', 'Deny', 'Cancel')[selected]}"
        ]
        if height >= 3:
            assert "https://api.example.com:443" in "".join(rows)


@pytest.mark.parametrize("approval, target", [
    ({"kind": "mcp_tool_call", "server": "docs", "tool_name": "publish"}, "docs ·publish"),
    ({"kind": "network_access", "host": "api.example.com", "protocol": "https", "port": 443},
     "https://api.example.com:443"),
])
def test_tiny_approval_shows_target_and_selected_action(approval, target):
    rows = _line_texts(tui_approval_content_lines(
        ["accept", "decline", "cancel"], approval=approval, width=10, max_height=4, selected_index=2,
    ))
    assert len(rows) <= 4 and all(get_cwidth(row) <= 10 for row in rows)
    assert target in "".join(rows)
    assert "›3 Cancel" in rows


def test_mcp_approval_card_uses_structured_fields_and_semantic_styles() -> None:
    approval = {
        "kind": "mcp_tool_call",
        "approval_id": "approval-mcp",
        "call_id": "call-mcp",
        "server": "github",
        "tool_name": "create_issue",
        "tool_title": "Create issue",
        "tool_description": "Create an issue in the selected repository.",
        "arguments": {
            "title": "Bug report",
            "authorization": "Bearer private",
        },
        "annotations": {
            "read_only_hint": False,
            "destructive_hint": False,
            "open_world_hint": False,
        },
        "connector_name": "GitHub",
        "connected_account_email": "user@example.com",
        "agent_id": "agent-worker",
        "agent_type": "worker",
        "agent_depth": 1,
        "environment_id": "workspace-write",
        "available_decisions": ["accept", "decline"],
    }

    lines = tui_approval_content_lines(
        ["accept", "decline"],
        approval=approval,
        width=72,
    )
    text_lines = _line_texts(lines)
    text = "\n".join(text_lines)

    assert 'Allow GitHub to run tool "create_issue"?' in text
    assert "Field 1/1" in text
    assert "authorization: [redacted]" in text
    assert "title: Bug report" in text
    assert "Server:" not in text and "Risk:" not in text
    assert "Run the tool and continue." in text
    assert "enter to submit | esc to cancel" in text
    assert "(y)" not in text
    assert any(style == "class:approval-mcp-prompt" for line in lines for style, _ in line)
    details = approval_command_pager_lines(approval)
    text_lines = _line_texts(details)
    ordered = [
        next(index for index, line in enumerate(text_lines) if line.startswith(label))
        for label in (
            "Server:",
            "Tool:",
            "Title:",
            "Description:",
            "Arguments (2):",
            "Risk:",
            "Connector:",
            "Account:",
            "Environment:",
        )
    ]
    assert ordered == sorted(ordered)
    assert "Agent worker · agent-worker" in text
    assert "Bearer private" not in text
    assert "[redacted]" in text
    assert any(
        style == "class:approval-mcp-write"
        for line in details
        for style, value in line
        if "external" in value or "write" in value
    )
    assert approval_pager_title(approval) == "M C P"


def test_mcp_approval_narrow_layout_keeps_prompt_and_options() -> None:
    lines = tui_approval_content_lines(
        ["accept", "acceptForSession", "decline"],
        approval={
            "kind": "mcp_tool_call",
            "approval_id": "approval-mcp-narrow",
            "call_id": "call-mcp-narrow",
            "server": "very-long-server-name",
            "tool_name": "create_issue_with_a_long_name",
            "tool_description": "Long description " * 10,
            "arguments": {"body": "value" * 100},
            "annotations": {"destructive_hint": True},
            "available_decisions": ["accept", "decline"],
        },
        width=24,
        max_height=10,
    )
    text_lines = _line_texts(lines)

    assert len(lines) <= 10
    assert all(get_cwidth(line) <= 24 for line in text_lines)
    assert "Allow the" in " ".join(text_lines)
    assert "very-long-server-name" in " ".join(text_lines)
    assert "create_issue" in " ".join(text_lines)
    assert any(line.startswith("› 1.") for line in text_lines)
    assert any(line.startswith("  3.") for line in text_lines)


def test_mcp_gateway_approval_keeps_operation_arguments_when_description_is_collapsed() -> None:
    decisions = ["accept", "acceptForSession", "acceptAndRemember", "cancel"]
    lines = tui_approval_content_lines(
        decisions,
        approval={
            "kind": "mcp_tool_call",
            "approval_id": "gateway-approval",
            "call_id": "gateway-call",
            "server": "sentry-acceptance",
            "tool_name": "execute_sentry_tool",
            "tool_description": "Detailed gateway documentation. " * 80,
            "arguments": {"name": "find_releases", "arguments": {}},
            "annotations": {"destructive_hint": True},
            "_local_mcp_approval": True,
            "available_decisions": decisions,
        },
        width=76,
        max_height=20,
    )
    text = "\n".join(_line_texts(lines))
    assert len(lines) <= 20
    assert "name: find_releases" in text
    assert "arguments: {}" in text
    assert "for this session" in text
    assert "Always allow" in text
    assert "Cancel this tool call" in text


def test_mcp_approval_codex_layout_and_three_parameter_limit() -> None:
    decisions = ["accept", "acceptForSession", "acceptAndRemember", "cancel"]
    approval = {
        "kind": "mcp_tool_call", "server": "docs", "tool_name": "publish",
        "_local_mcp_approval": True, "available_decisions": decisions,
        "arguments": {"d": "hidden", "b": "line\n next", "a": 1, "c": {"enabled": True}},
    }
    lines = tui_approval_content_lines(decisions, approval=approval, width=100)
    assert _line_texts(lines) == [
        "", "Field 1/1", 'Allow the docs MCP server to run tool "publish"?', "",
        "a: 1", "b: line next", 'c: {"enabled": true}', "",
        "› 1. Allow                   Run the tool and continue.",
        "  2. Allow for this session  Run the tool and remember this choice for this session.",
        "  3. Always allow            Run the tool and remember this choice for future tool calls.",
        "  4. Cancel                  Cancel this tool call",
        "", "ctrl+a details | enter to submit | esc to cancel", "",
    ]
    assert "hidden" in "\n".join(_line_texts(approval_command_pager_lines(approval)))


@pytest.mark.parametrize("width", [24, 36, 76, 100])
@pytest.mark.parametrize("height", [6, 10, 20])
def test_mcp_approval_layout_bounds_and_selected_option(width: int, height: int) -> None:
    decisions = ["accept", "acceptForSession", "acceptAndRemember", "cancel"]
    lines = tui_approval_content_lines(
        decisions, approval={
            "kind": "mcp_tool_call", "server": "docs", "tool_name": "publish",
            "arguments": {"body": "long value " * 80},
        }, width=width, max_height=height, selected_index=3,
    )
    text = _line_texts(lines)
    assert len(lines) <= height
    assert all(get_cwidth(line) <= width for line in text)
    assert any("› 4. Cancel" in line for line in text)


def test_patch_approval_uses_dedicated_fullscreen_title_and_preview() -> None:
    approval = {
        "tool": "apply_patch",
        "call_id": "call-patch",
        "arguments": {"patch": "*** Begin Patch"},
        "patch": "*** Begin Patch",
        "preview": {
            "delta": {
                "changes": [{
                    "path": "src/app.py",
                    "action": "modify",
                    "old_content": "old\n",
                    "new_content": "new\n",
                    "source_path": None,
                    "hunks": [{"lines": [
                        {"kind": "remove", "text": "old", "old_line": 1, "new_line": None},
                        {"kind": "add", "text": "new", "old_line": None, "new_line": 1},
                    ]}],
                }],
            },
            "files": [{"path": "src/app.py"}],
        },
    }

    assert approval_pager_title(approval) == "P A T C H"
    lines = approval_command_pager_lines(
        approval,
        terminal_capabilities=TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.UNKNOWN, "test"),
            color_support=TerminalColorSupport.fixed(
                TerminalColorLevel.ANSI16
            ),
        ),
    )
    text = ["".join(value for _style, value in line) for line in lines]
    assert text == ["• Edited src/app.py (+1 -1)", "    1 -old", "    1 +new"]
    header_styles = lines[0]
    assert header_styles[0] == ("dim", "• ")
    assert header_styles[1] == ("bold", "Edited")
    assert header_styles[2] == ("", " ")
    assert header_styles[3] == ("", "src/app.py")
    assert header_styles[6] == ("class:terminal.success", "+1")
    assert header_styles[8] == ("class:terminal.failure", "-1")

    card_lines = tui_approval_content_lines(
        ["accept", "decline"],
        approval=approval,
        width=80,
    )
    assert card_lines[1][0][0] == "class:approval-question"
    summary = next(line for line in card_lines if "Edited" in _line_texts([line])[0])
    assert summary[0] == ("class:approval-patch-action", "Edited")
    assert summary[2] == ("class:approval-patch-path", "src/app.py")
    compact = _line_texts(tui_approval_content_lines(
        ["accept", "decline"], approval=approval, width=28, max_height=6,
    ))
    assert compact[1:4] == ["Edit src/app.py", "-old", "+new"]
    assert not TUI_APPROVAL_STYLE.get_attrs_for_style_str(
        "class:approval-patch-path"
    ).bold

    rich_capabilities = TerminalCapabilities(
        identity=TerminalIdentity(TerminalKind.WINDOWS_TERMINAL, "Windows Terminal"),
        color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
        theme=TerminalTheme(background=(31, 31, 31)),
    )
    rich_lines = approval_command_pager_lines(
        approval,
        terminal_capabilities=rich_capabilities,
    )
    assert any(
        "bg:#4A221D" in style
        for line in rich_lines
        for style, _value in line
    )
    assert any(
        "bg:#213A2B" in style
        for line in rich_lines
        for style, _value in line
    )


def test_approval_content_keeps_question_without_card_title() -> None:
    approval = {
        "tool": "shell_command",
        "command": "pytest -q",
        "prompt": "Approve this command?",
        "show_timer": False,
    }

    lines = tui_approval_content_lines(
        ["accept", "decline"],
        approval=approval,
    )
    text_lines = ["".join(text for _, text in line) for line in lines]
    command_index = text_lines.index("$ pytest -q")

    assert text_lines[0] == ""
    assert text_lines[1] == "Would you like to run the following command?"
    assert lines[1][0][0] == "class:approval-question"
    assert text_lines[command_index - 1] == ""
    assert text_lines[command_index + 1] == ""
    assert text_lines[-2] == ""
    assert text_lines[-1] == (
        "Press enter to confirm or esc to cancel"
    )
    assert "Review command" not in "\n".join(text_lines)


def test_subagent_approval_displays_trusted_source_before_question() -> None:
    lines = tui_approval_content_lines(
        ["accept", "decline"],
        approval={
            "tool": "shell_command",
            "command": "pytest -q",
            "agent_id": "agent_review",
            "agent_type": "review",
            "show_timer": False,
        },
        width=32,
    )
    text_lines = _line_texts(lines)

    assert text_lines[0] == ""
    assert text_lines[1] == "Would you like to run the"
    assert "Agent review · agent_review" in text_lines
    assert all(get_cwidth(line) <= 32 for line in text_lines)

    constrained = tui_approval_content_lines(
        ["accept", "acceptForSession", "decline"],
        approval={
            "tool": "shell_command",
            "command": "pytest -q",
            "agent_id": "agent_review",
            "agent_type": "review",
            "show_timer": False,
        },
        width=32,
        max_height=5,
    )
    compact = _line_texts(constrained)
    assert "Agent review · agent_review" in compact
    assert "$ pytest -q" in compact
    assert "1/3" in compact[0] and "ctrl+a" in compact[0]


def test_multiline_command_preserves_lines_and_prefix_alignment() -> None:
    lines = tui_approval_content_lines(
        ["accept", "decline"],
        approval={
            "tool": "shell_command",
            "command": "echo first\necho second\necho third",
            "prompt": "Approve?",
            "show_timer": False,
        },
        width=40,
    )
    text_lines = _line_texts(lines)
    command_index = text_lines.index("$ echo first")

    assert text_lines[command_index:command_index + 3] == [
        "$ echo first",
        "  echo second",
        "  echo third",
    ]
    assert text_lines[command_index + 3] == ""


def test_approval_displays_environment_and_justification_only() -> None:
    lines = tui_approval_content_lines(
        ["accept", "acceptForSession", "decline"],
        approval={
            "tool": "shell_command",
            "command": "git clone https://example.test/repo.git",
            "environment": "local",
            "justification": "需要下载官方仓库以检查源码",
            "reason": "legacy request reason must not be displayed",
            "show_timer": False,
        },
        width=80,
    )
    text_lines = _line_texts(lines)

    assert text_lines[0] == ""
    assert "Environment: local" in text_lines
    assert "Reason: 需要下载官方仓库以检查源码" in text_lines
    assert "legacy request reason" not in "\n".join(text_lines)
    assert text_lines[-2] == ""
    assert text_lines[-1] == (
        "Press enter to confirm or esc to cancel"
    )


def test_approval_renders_canonical_reason_without_justification() -> None:
    lines = tui_approval_content_lines(
        ["accept", "decline"],
        approval={
            "tool": "shell_command",
            "command": "pytest -q",
            "environment": "local",
            "reason": "需要运行定向测试",
            "show_timer": False,
        },
        width=80,
    )

    assert "Reason: 需要运行定向测试" in _line_texts(lines)


def test_long_command_wraps_within_content_width() -> None:
    lines = tui_approval_content_lines(
        ["accept", "decline"],
        approval={
            "tool": "shell_command",
            "command": f"echo {'路' * 18}",
            "prompt": "Approve?",
            "show_timer": False,
        },
        width=16,
    )
    text_lines = _line_texts(lines)
    command_index = next(
        index for index, line in enumerate(text_lines)
        if line.startswith("$ ")
    )
    command_lines = text_lines[command_index:text_lines.index("", command_index)]

    assert len(command_lines) > 1
    assert command_lines[0].startswith("$ ")
    assert all(line.startswith(("$ ", "  ")) for line in command_lines)
    assert all(get_cwidth(line) <= 16 for line in text_lines)


def test_approval_filters_controls_before_wrapping() -> None:
    width = 24
    lines = tui_approval_content_lines(
        ["accept", "decline"],
        approval={
            "tool": "shell_command",
            "command": "adb devices\x1b]52;c;payload\x1b\\\tid",
            "prompt": "Approve?\x1bPprivate\x1b\\",
            "show_timer": False,
        },
        width=width,
    )
    text_lines = _line_texts(lines)
    text = "\n".join(text_lines)

    assert "\x1b" not in text
    assert "payload" not in text
    assert "private" not in text
    assert all(get_cwidth(line) <= width for line in text_lines)


def test_command_truncation_keeps_head_tail_and_all_options() -> None:
    lines = tui_approval_content_lines(
        ["accept", "acceptForSession", "decline"],
        approval={
            "tool": "shell_command",
            "command": "\n".join(f"echo line-{index}" for index in range(12)),
            "prompt": "Approve?",
            "show_timer": False,
        },
        width=60,
        max_height=13,
    )
    text_lines = _line_texts(lines)

    assert len(lines) == 13
    command_index = text_lines.index("$ echo line-0")
    omitted_index = next(
        index for index, line in enumerate(text_lines)
        if "display lines omitted" in line
    )
    assert omitted_index > command_index
    assert text_lines[omitted_index + 1] == "  echo line-11"
    option_index = next(
        index for index, line in enumerate(text_lines)
        if line.startswith("› 1. ")
    )
    assert text_lines[option_index + 1].startswith("  2. ")
    assert text_lines[option_index + 2].startswith("  3. ")


@pytest.mark.parametrize("height", [5, 7])
def test_command_preview_uses_available_rows_and_marks_truncation(height) -> None:
    lines = tui_approval_content_lines(
        ["accept", "acceptForSession", "decline"],
        approval={
            "tool": "shell_command",
            "command": "\n".join(f"echo line-{index}" for index in range(12)),
            "prompt": "Approve?",
            "show_timer": False,
        },
        width=40,
        max_height=height,
    )
    text_lines = _line_texts(lines)

    assert len(lines) == height
    assert text_lines[1].startswith("$ echo line-0")
    assert text_lines[-4].endswith(" …")
    assert "ctrl+a" in text_lines[0]
    assert any(line.startswith("› 1. ") for line in text_lines)


@pytest.mark.parametrize("width,height", [(48, 11), (28, 9), (16, 6)])
def test_short_patch_keeps_filename_diff_and_decision_during_navigation(width, height):
    path = "/项目/" + "路径/" * 30 + "delta.txt"
    patch = f"*** Update File: {path}\n@@ -1 +1 @@\n-old\n+new"
    approval = {"tool": "apply_patch", "patch": patch, "environment_id": "host", "reason": "审批测试"}
    decisions = ["accept", "acceptForSession", "decline", "cancel"]
    positions = set()
    for selected in range(len(decisions)):
        lines = _line_texts(tui_approval_content_lines(
            decisions, approval=approval, width=width, max_height=height, selected_index=selected,
        ))
        assert len(lines) <= height and all(get_cwidth(row) <= width for row in lines)
        assert "ctrl+a" in lines[0] and any(row.endswith("delta.txt") for row in lines)
        assert "-old" in lines and "+new" in lines
        assert sum(row.startswith(f"› {selected + 1}.") for row in lines) == 1
        positions.add((len(lines), lines.index("-old"), lines.index("+new")))
    assert len(positions) == 1
    assert path in "\n".join(_line_texts(approval_command_pager_lines(approval)))


def test_tiny_command_keeps_payload_after_shell_wrapper_and_respects_details_key():
    keymap = TuiRuntimeKeymap.from_config({"tui": {"keymap": {"approval": {"expand_details": "f18"}}}})
    command = '''/bin/zsh -lc "python3 -c 'print(372314+7)'"'''
    lines = _line_texts(tui_approval_content_lines(
        ["accept", "acceptWithExecpolicyAmendment", "cancel"],
        approval={"tool": "exec_command", "command": command, "reason": "申请命令执行权限"},
        width=16, max_height=6, selected_index=2, keymap=keymap.approval,
    ))
    assert command in "".join(lines)
    assert "f18" in lines[0] and "ctrl+a" not in lines[0]
    assert lines[-1].startswith("› 3. Cancel")
    assert all(get_cwidth(row) <= 16 for row in lines)


def test_approval_layout_respects_width_and_height_budgets() -> None:
    approval = {
        "tool": "shell_command",
        "command": "\n".join(
            f"echo 第{index}行 {'x' * 24}"
            for index in range(10)
        ),
        "prompt": "Would you like to approve this command?",
        "show_timer": False,
    }

    for width in (8, 12, 20, 40):
        for height in range(5, 13):
            lines = tui_approval_content_lines(
                ["accept", "acceptForSession", "decline"],
                approval=approval,
                width=width,
                max_height=height,
            )

            assert len(lines) <= height
            assert all(
                get_cwidth(text) <= width
                for text in _line_texts(lines)
            )


def test_approval_surface_uses_no_background() -> None:
    classes = (
        "approval-card",
        "approval-question",
        "approval-context",
        "approval-option",
        "approval-option-selected",
        "approval-command",
        "approval-mcp-label",
        "approval-mcp-value",
        "approval-mcp-connector",
        "approval-mcp-readonly",
        "approval-mcp-write",
        "approval-mcp-destructive",
        "approval-mcp-unknown",
    )

    assert all(
        TUI_APPROVAL_STYLE.get_attrs_for_style_str(
            f"class:{style_class}"
        ).bgcolor == ""
        for style_class in classes
    )
    question = TUI_APPROVAL_STYLE.get_attrs_for_style_str(
        "class:approval-question"
    )
    assert question.color == ""
    assert question.bold


@pytest.mark.parametrize("background", ((0, 0, 0), (255, 255, 255)))
def test_approval_question_uses_terminal_default_foreground(
    background: tuple[int, int, int],
) -> None:
    style = build_tui_application_style(
        Style.from_dict({}),
        TUI_APPROVAL_STYLE,
        Style.from_dict({}),
        capabilities=TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.ITERM2, "iTerm2"),
            color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
            theme=TerminalTheme(background=background),
        ),
    )

    question = style.get_attrs_for_style_str("class:approval-question")
    assert question.color == "default"
    assert question.bold


@pytest.mark.parametrize(
    ("kind", "name", "input_background", "card_background"),
    (
        (
            TerminalKind.WINDOWS_TERMINAL,
            "Windows Terminal",
            "1F1F1F",
            "1F1F1F",
        ),
        (
            TerminalKind.APPLE_TERMINAL,
            "Apple Terminal",
            "1F1F1F",
            "1F1F1F",
        ),
    ),
)
def test_surface_background_depends_on_terminal_support(
    kind: TerminalKind,
    name: str,
    input_background: str,
    card_background: str,
) -> None:
    empty = Style.from_dict({})
    style = build_tui_application_style(
        empty,
        TUI_APPROVAL_STYLE,
        empty,
        capabilities=TerminalCapabilities(
            identity=TerminalIdentity(
                kind,
                name,
            ),
            color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
            theme=TerminalTheme(background=(0, 0, 0)),
        ),
    )

    assert style.get_attrs_for_style_str(
        "class:input-surface"
    ).bgcolor == input_background
    assert style.get_attrs_for_style_str(
        "class:approval-card"
    ).bgcolor == card_background
    assert style.get_attrs_for_style_str(
        "class:menu-card"
    ).bgcolor == card_background


def test_light_menu_surface_uses_dark_cyan_selection_without_row_background() -> None:
    style = build_tui_application_style(
        Style.from_dict({}),
        TUI_APPROVAL_STYLE,
        Style.from_dict({}),
        capabilities=TerminalCapabilities(
            identity=TerminalIdentity(
                TerminalKind.WINDOWS_TERMINAL,
                "Windows Terminal",
            ),
            color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
            theme=TerminalTheme(background=(255, 255, 255)),
        ),
    )

    for style_class in (
        "tui-menu.index.active",
        "tui-menu.label.active",
        "tui-menu.detail-selected",
    ):
        attrs = style.get_attrs_for_style_str(f"class:{style_class}")
        assert attrs.color == "005F87"
        assert attrs.bgcolor == ""


@pytest.mark.parametrize("background", [(0, 0, 0), (255, 255, 255), None])
@pytest.mark.parametrize("color_level", [TerminalColorLevel.TRUECOLOR, TerminalColorLevel.ANSI256, TerminalColorLevel.ANSI16, TerminalColorLevel.NONE])
def test_all_numbered_menu_prefixes_remain_bright_after_theme_composition(background, color_level):
    runtime = TuiRuntime(terminal_capabilities=TerminalCapabilities(
        identity=TerminalIdentity(TerminalKind.WEZTERM, "WezTerm"),
        color_support=TerminalColorSupport.fixed(color_level),
        theme=TerminalTheme(background=background),
    ))
    style = runtime.screen.application.style
    for style_class in ("tui-menu.index", "tui-menu.index.active", "tui-menu.index.disabled", "directory-trust.option", "directory-trust.option.selected"):
        assert not style.get_attrs_for_style_str(f"class:{style_class}").dim
    assert style.get_attrs_for_style_str("class:tui-menu.index.active").bold
    assert style.get_attrs_for_style_str("class:tui-menu.detail").dim
    for selected in range(3):
        lines = tui_approval_content_lines(
            ["accept", "acceptForSession", "decline"],
            approval={"tool": "shell_command", "command": "pytest -q", "show_timer": False},
            selected_index=selected,
            width=80,
        )
        prefixes = [
            (token_style, text) for line in lines for token_style, text in line
            if text.strip().lstrip("› ") in {"1.", "2.", "3."}
        ]
        assert len(prefixes) == 3
        assert all(not style.get_attrs_for_style_str(token_style).dim for token_style, _ in prefixes)


@pytest.mark.parametrize(
    "capabilities",
    (
        TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.UNKNOWN, "unknown"),
            color_support=TerminalColorSupport.fixed(TerminalColorLevel.UNKNOWN),
            theme=TerminalTheme(background=(0, 0, 0)),
        ),
        TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.WEZTERM, "WezTerm"),
            color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
        ),
    ),
)
def test_incomplete_terminal_capability_keeps_surfaces_transparent(
    capabilities,
) -> None:
    empty = Style.from_dict({})
    style = build_tui_application_style(
        empty,
        TUI_APPROVAL_STYLE,
        empty,
        capabilities=capabilities,
    )

    assert style.get_attrs_for_style_str(
        "class:input-surface"
    ).bgcolor == "default"
    assert style.get_attrs_for_style_str(
        "class:approval-card"
    ).bgcolor == ""


def test_ansi256_surface_uses_quantized_background() -> None:
    style = build_tui_application_style(
        Style.from_dict({}),
        TUI_APPROVAL_STYLE,
        Style.from_dict({}),
        capabilities=TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.ITERM2, "iTerm2"),
            color_support=TerminalColorSupport.fixed(TerminalColorLevel.ANSI256),
            theme=TerminalTheme(background=(0, 0, 0)),
        ),
    )

    assert style.get_attrs_for_style_str(
        "class:input-surface"
    ).bgcolor == "1C1C1C"


def test_light_terminal_uses_darkened_surface_and_readable_selection() -> None:
    empty = Style.from_dict({})
    style = build_tui_application_style(
        empty,
        TUI_APPROVAL_STYLE,
        empty,
        capabilities=TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.ITERM2, "iTerm2"),
            color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
            theme=TerminalTheme(background=(255, 255, 255)),
        ),
    )

    assert style.get_attrs_for_style_str(
        "class:input-surface"
    ).bgcolor == "F5F5F5"
    selected = style.get_attrs_for_style_str(
        "class:approval-option-selected"
    )
    shortcut = style.get_attrs_for_style_str("class:approval-shortcut")
    model = style.get_attrs_for_style_str("class:footer.model")
    brand = style.get_attrs_for_style_str("class:footer.brand")
    assert selected.color == "005F87"
    assert selected.bold
    assert shortcut.color == "default"
    assert model.color == "3E4752"
    assert brand.color == "31695E"
    assert brand.bold and not model.bold
    assert style.get_attrs_for_style_str("class:footer.access.full").color == "82602D"
    assert style.get_attrs_for_style_str("class:footer.workspace").color == "66707C"
    assert style.get_attrs_for_style_str(
        "class:transcript.overlay.selection"
    ).color == "default"


@pytest.mark.parametrize(
    ("level", "selection_background", "brand_color", "reverse"),
    (
        (TerminalColorLevel.TRUECOLOR, "1F1F1F", "92BEB5", False),
        (TerminalColorLevel.ANSI256, "1C1C1C", "87AFAF", False),
        (TerminalColorLevel.ANSI16, "default", "ansibrightcyan", True),
    ),
)
def test_dark_terminal_uses_cyan_selection_semantics(
    level: TerminalColorLevel,
    selection_background: str,
    brand_color: str,
    reverse: bool,
) -> None:
    style = build_tui_application_style(
        Style.from_dict({}),
        TUI_APPROVAL_STYLE,
        Style.from_dict({}),
        capabilities=TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.ITERM2, "iTerm2"),
            color_support=TerminalColorSupport.fixed(level),
            theme=TerminalTheme(background=(0, 0, 0)),
        ),
    )

    selected = style.get_attrs_for_style_str(
        "class:approval-option-selected"
    )
    transcript = style.get_attrs_for_style_str(
        "class:transcript.overlay.selection"
    )
    brand = style.get_attrs_for_style_str("class:footer.brand")

    assert selected.color == {
        TerminalColorLevel.TRUECOLOR: "7DE0CD",
        TerminalColorLevel.ANSI256: "5FD7D7",
        TerminalColorLevel.ANSI16: "ansicyan",
    }[level]
    assert selected.bold
    assert brand.color == brand_color
    assert brand.bold
    assert transcript.bgcolor == selection_background
    assert transcript.color == "default"
    assert transcript.reverse is reverse


@pytest.mark.parametrize(
    ("level", "expected"),
    (
        (
            TerminalColorLevel.TRUECOLOR,
            ("7DE0CD", "default", "7DE0CD", "86D9AE", "E5B978", "F08088", "default"),
        ),
        (
            TerminalColorLevel.ANSI256,
            ("5FD7D7", "default", "5FD7D7", "87D7AF", "D7AF5F", "FF8787", "default"),
        ),
        (
            TerminalColorLevel.ANSI16,
            ("ansicyan", "default", "ansicyan", "ansigreen", "ansiyellow", "ansired", "default"),
        ),
        (
            TerminalColorLevel.UNKNOWN,
            ("ansicyan", "default", "ansicyan", "ansigreen", "ansiyellow", "ansired", "default"),
        ),
        (
            TerminalColorLevel.NONE,
            ("default", "default", "default", "default", "default", "default", "default"),
        ),
    ),
)
def test_mcp_semantic_colors_degrade_by_terminal_capability(
    level: TerminalColorLevel,
    expected: tuple[str, ...],
) -> None:
    style = build_tui_application_style(
        Style.from_dict({}),
        TUI_APPROVAL_STYLE,
        Style.from_dict({}),
        capabilities=TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.ITERM2, "iTerm2"),
            color_support=TerminalColorSupport.fixed(level),
            theme=TerminalTheme(background=(0, 0, 0)),
        ),
    )
    classes = (
        "approval-mcp-label",
        "approval-mcp-value",
        "approval-mcp-connector",
        "approval-mcp-readonly",
        "approval-mcp-write",
        "approval-mcp-destructive",
        "approval-mcp-unknown",
    )

    assert tuple(
        style.get_attrs_for_style_str(f"class:{style_class}").color
        for style_class in classes
    ) == expected
    assert style.get_attrs_for_style_str("class:approval-mcp-label").bold
    assert style.get_attrs_for_style_str("class:approval-mcp-unknown").dim


def test_mcp_semantic_colors_use_readable_light_palette() -> None:
    style = build_tui_application_style(
        Style.from_dict({}),
        TUI_APPROVAL_STYLE,
        Style.from_dict({}),
        capabilities=TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.ITERM2, "iTerm2"),
            color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
            theme=TerminalTheme(background=(255, 255, 255)),
        ),
    )

    assert style.get_attrs_for_style_str(
        "class:approval-mcp-label"
    ).color == "005F87"
    assert style.get_attrs_for_style_str(
        "class:approval-mcp-value"
    ).color == "default"
    assert style.get_attrs_for_style_str(
        "class:approval-mcp-destructive"
    ).color == "A82B3B"


@pytest.mark.anyio
async def test_local_mcp_persistent_shortcut_returns_declared_decision() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval
    assert approval.begin({
        "kind": "mcp_tool_call",
        "id": "approval-mcp-persistent",
        "tool": "mcp__docs__publish",
        "server": "docs",
        "tool_name": "publish",
        "arguments": {"value": 1},
        "_local_mcp_approval": True,
        "available_decisions": [
            "accept",
            "acceptForSession",
            "acceptAndRemember",
            "decline",
        ],
    })

    _invoke_approval_binding(approval, ("p",))

    assert await approval.wait() == "acceptAndRemember"
    await approval.dismiss()


@pytest.mark.anyio
async def test_mcp_pending_card_accepts_only_the_first_submission() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval
    assert approval.begin({
        "kind": "mcp_tool_call",
        "id": "approval-mcp-single-submit",
        "call_id": "call-mcp-single-submit",
        "tool": "mcp__docs__publish",
        "server": "docs",
        "tool_name": "publish",
        "arguments": {"value": 1},
        "_local_mcp_approval": True,
        "available_decisions": ["accept", "decline"],
    })
    state = approval.state
    assert state is not None

    approval.finish("accept")
    approval.finish("decline")

    assert state.future.done()
    assert await approval.wait() == "accept"
    assert approval.state is state
    await approval.dismiss()
    assert approval.state is None


def test_shell_actions_use_cyan_semantics_and_process_footer_is_dim() -> None:
    style = build_tui_application_style(
        Style.from_dict({}),
        TUI_APPROVAL_STYLE,
        Style.from_dict({}),
        capabilities=TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.ITERM2, "iTerm2"),
            color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
            theme=TerminalTheme(background=(0, 0, 0)),
        ),
    )

    process_footer = style.get_attrs_for_style_str(
        "class:process-status.background"
    )
    assert process_footer.dim

    shell_action = style.get_attrs_for_style_str("class:shell.title.action")
    assert shell_action.color == "7DE0CD"
    assert shell_action.bold
    assert not shell_action.dim


def test_theme_foreground_drives_separator_contrast() -> None:
    style = build_tui_application_style(
        Style.from_dict({}),
        TUI_APPROVAL_STYLE,
        Style.from_dict({}),
        capabilities=TerminalCapabilities(
            identity=TerminalIdentity(TerminalKind.ITERM2, "iTerm2"),
            color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
            theme=TerminalTheme(
                foreground=(200, 200, 200),
                background=(0, 0, 0),
            ),
        ),
    )

    separator = style.get_attrs_for_style_str("class:ps.separator")

    assert separator.color == "282828"
    assert not separator.dim
    assert style.get_attrs_for_style_str("class:footer.separator").color == "5B6673"


def test_selected_session_shortcut_uses_118_style() -> None:
    lines = tui_approval_content_lines(
        ["accept", "acceptForSession", "decline"],
        approval={
            "tool": "shell_command",
            "command": "pytest -q",
            "show_timer": False,
        },
        selected_index=1,
        width=80,
    )
    session_line = next(
        line
        for line in lines
        if "Yes, for this session" in "".join(text for _, text in line)
    )

    assert session_line[-4:] == [
        ("class:approval-option-selected", " "),
        ("class:approval-option-selected", "("),
        ("class:approval-shortcut-selected", "a"),
        ("class:approval-option-selected", ")"),
    ]
    shortcut = TUI_APPROVAL_STYLE.get_attrs_for_style_str(
        "class:approval-shortcut-selected"
    )
    assert shortcut.color == ""
    assert shortcut.bold


def test_unselected_shortcuts_remain_visible_on_filled_surface() -> None:
    shortcut = TUI_APPROVAL_STYLE.get_attrs_for_style_str(
        "class:approval-shortcut"
    )

    assert shortcut.color == ""
    assert shortcut.bold
    assert not shortcut.dim


@pytest.mark.anyio
async def test_approval_fills_width_and_is_not_limited_to_fourteen_rows() -> None:
    runtime = TuiRuntime()
    command = "\n".join(f"echo line-{index}" for index in range(20))
    task = asyncio.create_task(runtime.screen.approval.request({
        "tool": "shell_command",
        "command": command,
        "show_timer": False,
    }))
    await asyncio.sleep(0)

    fragments = runtime.screen.approval.fragments()
    fragment_text = "".join(text for _, text in fragments)

    assert fragments[0] == ("class:approval-card", "  ")
    assert fragment_text.count("\n  \n") == 2
    assert fragment_text.startswith("  \n")
    assert fragment_text.endswith("\n  ")
    assert not fragment_text.endswith("\n")
    footer_text = "".join(
        text for _, text in runtime.screen.approval.footer_fragments()
    )
    assert footer_text == (
        "  Press enter to confirm or esc to cancel"
    )
    assert runtime.screen.approval_footer_window.style == ""
    assert runtime.screen.approval_window.width is None
    assert not runtime.screen.approval_window.dont_extend_width()
    assert "class:input-surface" in runtime.screen.input.window.style
    assert runtime.screen.input.window.width is None
    assert not runtime.screen.input.window.dont_extend_width()
    for padding in (
        runtime.screen.input_top_padding,
        runtime.screen.input_bottom_padding,
    ):
        assert padding.style == "class:input-surface"
        assert padding.width is None
        assert not padding.dont_extend_width()
    assert runtime.screen._active_view_layout().total_height > 14

    runtime.screen.approval.finish("decline")
    await task


@pytest.mark.anyio
async def test_approval_selection_resets_between_requests() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval
    request = {
        "tool": "shell_command",
        "command": "pytest -q",
        "show_timer": False,
    }

    assert approval.begin(request)
    approval._move(2)
    selected_fragments = approval.fragments()
    assert any(
        style == "class:approval-option-selected" and text.startswith("No,")
        for style, text in selected_fragments
    )
    approval.finish("decline")
    assert await approval.wait() == "decline"
    await approval.dismiss()

    assert approval.begin(request)
    reset_fragments = approval.fragments()
    assert any(
        style == "class:approval-option-selected" and text.startswith("Yes,")
        for style, text in reset_fragments
    )
    approval.finish("decline")
    await approval.dismiss()


@pytest.mark.anyio
async def test_approval_amendment_replaces_session_choice() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval
    request = {
        "tool": "shell_command",
        "command": "git clone https://example.test/repo.git",
        "show_timer": False,
        "proposed_execpolicy_amendment": {
            "id": "amendment_1",
            "command_prefix": ["git", "clone"],
            "display": "git clone",
        },
    }

    assert approval.begin(request)
    assert approval.state is not None
    assert approval.state.decisions == [
        "accept", "acceptWithExecpolicyAmendment", "decline"
    ]
    assert "commands that start with `git clone`" in "".join(
        text for _style, text in approval.fragments()
    )

    approval.finish("acceptForSession")
    assert not approval.state.future.done()
    _invoke_approval_binding(approval, ("p",))
    assert await approval.wait() == "acceptWithExecpolicyAmendment"
    await approval.dismiss()


@pytest.mark.anyio
async def test_approval_ctrl_c_returns_hidden_cancel() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval

    assert approval.begin({
        "tool": "shell_command",
        "command": "pytest -q",
        "show_timer": False,
    })
    assert approval.state is not None
    assert approval.state.decisions == [
        "accept", "acceptForSession", "decline"
    ]

    _invoke_approval_binding(approval, (Keys.ControlC,))

    assert await approval.wait() == "cancel"
    await approval.dismiss()


@pytest.mark.anyio
@pytest.mark.parametrize("keys", ((Keys.Escape,), ("n",)))
async def test_command_approval_cancel_shortcuts_abort_turn(keys) -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval

    assert approval.begin({
        "kind": "command",
        "tool": "shell_command",
        "command": "pytest -q",
        "available_decisions": ["accept", "decline", "cancel"],
        "show_timer": False,
    })

    _invoke_approval_binding(approval, keys)

    assert await approval.wait() == "cancel"
    await approval.dismiss()


@pytest.mark.anyio
async def test_command_approval_c_is_not_an_unadvertised_shortcut() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval

    assert approval.begin({
        "kind": "command",
        "tool": "shell_command",
        "command": "pytest -q",
        "available_decisions": ["accept", "decline", "cancel"],
        "show_timer": False,
    })
    assert approval.state is not None

    _invoke_approval_binding(approval, ("c",))

    assert not approval.state.future.done()
    approval.finish("cancel")
    await approval.dismiss()


@pytest.mark.anyio
async def test_command_approval_d_declines_without_cancelling_turn() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval

    assert approval.begin({
        "kind": "command",
        "tool": "shell_command",
        "command": "pytest -q",
        "available_decisions": ["accept", "decline", "cancel"],
        "show_timer": False,
    })

    _invoke_approval_binding(approval, ("d",))

    assert await approval.wait() == "decline"
    await approval.dismiss()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("keys", "expected"),
    (
        (("n",), "decline"),
        ((Keys.Escape,), "cancel"),
        (("c",), "cancel"),
    ),
)
async def test_mcp_approval_uses_distinct_decline_and_cancel_shortcuts(
    keys,
    expected,
) -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval

    assert approval.begin({
        "kind": "mcp_tool_call",
        "approval_id": "approval-mcp-shortcut",
        "call_id": "call-mcp-shortcut",
        "server": "test",
        "tool_name": "read",
        "available_decisions": ["accept", "decline", "cancel"],
        "show_timer": False,
    })

    _invoke_approval_binding(approval, keys)

    assert await approval.wait() == expected
    await approval.dismiss()


@pytest.mark.anyio
async def test_mcp_approval_d_is_not_an_unadvertised_shortcut() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval

    assert approval.begin({
        "kind": "mcp_tool_call",
        "approval_id": "approval-mcp-no-d",
        "call_id": "call-mcp-no-d",
        "server": "test",
        "tool_name": "read",
        "available_decisions": ["accept", "decline", "cancel"],
        "show_timer": False,
    })
    assert approval.state is not None

    _invoke_approval_binding(approval, ("d",))

    assert not approval.state.future.done()
    approval.finish("cancel")
    await approval.dismiss()


@pytest.mark.anyio
@pytest.mark.parametrize("keys", ((Keys.Escape,), ("d",)))
async def test_permissions_cancel_surface_declines_without_interrupting_turn(
    keys,
) -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval

    assert approval.begin({
        "kind": "request_permissions",
        "approval_id": "approval-permissions-shortcut",
        "call_id": "call-permissions-shortcut",
        "permissions": {"network": {"enabled": True}},
        "available_decisions": [
            "grantForTurn",
            "grantForSession",
            "decline",
            "cancel",
        ],
        "show_timer": False,
    })

    _invoke_approval_binding(approval, keys)

    assert await approval.wait() == "decline"
    await approval.dismiss()


@pytest.mark.anyio
async def test_approval_queue_advances_fifo_without_restoring_input() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval
    coordinator = ApprovalCoordinator(runtime)
    first = asyncio.create_task(coordinator.request({
        "id": "first",
        "tool": "shell_command",
        "command": "echo first",
        "show_timer": False,
    }))
    await _wait_for_presented_approval(approval, "first")
    second = asyncio.create_task(coordinator.request({
        "id": "second",
        "tool": "shell_command",
        "command": "echo second",
        "show_timer": False,
    }))
    await _wait_for_pending_count(approval, 1)

    assert approval.state is not None
    assert approval.state.presentation.context.approval_id == "first"
    assert approval.pending_count == 1
    assert runtime.screen.bottom_pane.active_surface == "approval"
    assert "1 approval waiting · tab next" in "".join(
        text for _style, text in approval.fragments()
    )

    _invoke_approval_binding(approval, (Keys.ControlI,))
    await _wait_for_presented_approval(approval, "second")
    assert not first.done() and not second.done()
    _invoke_approval_binding(approval, (Keys.ControlI,))
    await _wait_for_presented_approval(approval, "first")
    assert not first.done() and not second.done()
    approval.finish("accept")

    assert await first == "accept"
    await _wait_for_presented_approval(approval, "second")
    assert approval.state is not None
    assert approval.state.presentation.context.approval_id == "second"
    assert approval.pending_count == 0
    assert runtime.screen.bottom_pane.active_surface == "approval"

    approval.finish("decline")

    assert await second == "decline"
    assert not approval.active
    assert runtime.screen.bottom_pane.active_surface is None


@pytest.mark.anyio
async def test_approval_ctrl_c_cancels_current_and_pending_requests() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval
    coordinator = ApprovalCoordinator(runtime)
    first = asyncio.create_task(coordinator.request({
        "id": "first",
        "tool": "shell_command",
        "command": "echo first",
        "show_timer": False,
    }))
    await _wait_for_presented_approval(approval, "first")
    second = asyncio.create_task(coordinator.request({
        "id": "second",
        "tool": "shell_command",
        "command": "echo second",
        "show_timer": False,
    }))
    await _wait_for_pending_count(approval, 1)

    _invoke_approval_binding(approval, (Keys.ControlC,))

    assert await asyncio.gather(first, second) == ["cancel", "cancel"]
    assert not approval.active
    assert approval.pending_count == 0
    assert runtime.screen.bottom_pane.active_surface is None


@pytest.mark.anyio
async def test_approval_close_settles_current_and_pending_requests() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval
    coordinator = ApprovalCoordinator(runtime)
    first = asyncio.create_task(coordinator.request({
        "id": "first",
        "tool": "shell_command",
        "command": "echo first",
        "show_timer": False,
    }))
    await _wait_for_presented_approval(approval, "first")
    second = asyncio.create_task(coordinator.request({
        "id": "second",
        "tool": "shell_command",
        "command": "echo second",
        "show_timer": False,
    }))
    await _wait_for_pending_count(approval, 1)

    await coordinator.close()

    assert await asyncio.gather(first, second) == ["decline", "decline"]
    assert not approval.active
    assert approval.pending_count == 0


@pytest.mark.anyio
async def test_cancelling_current_approval_advances_to_pending_request() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval
    coordinator = ApprovalCoordinator(runtime)
    first = asyncio.create_task(coordinator.request({
        "id": "first",
        "tool": "shell_command",
        "command": "echo first",
        "show_timer": False,
    }))
    await _wait_for_presented_approval(approval, "first")
    second = asyncio.create_task(coordinator.request({
        "id": "second",
        "tool": "shell_command",
        "command": "echo second",
        "show_timer": False,
    }))
    await _wait_for_pending_count(approval, 1)

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    await _wait_for_presented_approval(approval, "second")
    assert approval.state is not None
    assert approval.state.presentation.context.approval_id == "second"
    assert approval.pending_count == 0
    assert runtime.screen.bottom_pane.active_surface == "approval"

    approval.finish("accept")
    assert await second == "accept"


@pytest.mark.anyio
async def test_cancelling_pending_approval_keeps_current_request() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval
    coordinator = ApprovalCoordinator(runtime)
    first = asyncio.create_task(coordinator.request({
        "id": "first",
        "tool": "shell_command",
        "command": "echo first",
        "show_timer": False,
    }))
    await _wait_for_presented_approval(approval, "first")
    second = asyncio.create_task(coordinator.request({
        "id": "second",
        "tool": "shell_command",
        "command": "echo second",
        "show_timer": False,
    }))
    await _wait_for_pending_count(approval, 1)

    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second

    assert approval.state is not None
    assert approval.state.presentation.context.approval_id == "first"
    assert approval.pending_count == 0

    approval.finish("decline")
    assert await first == "decline"


@pytest.mark.anyio
async def test_queued_approval_is_presented_after_current_resolution() -> None:
    runtime = TuiRuntime()
    approval = runtime.screen.approval
    coordinator = ApprovalCoordinator(runtime)
    first = asyncio.create_task(coordinator.request({
        "id": "first",
        "tool": "shell_command",
        "command": "echo first",
        "show_timer": False,
    }))
    await _wait_for_presented_approval(approval, "first")
    queued = asyncio.create_task(coordinator.request({
        "id": "queued",
        "tool": "shell_command",
        "command": "echo queued",
    }))
    following = asyncio.create_task(coordinator.request({
        "id": "following",
        "tool": "shell_command",
        "command": "echo following",
        "show_timer": False,
    }))
    await _wait_for_pending_count(approval, 2)
    approval.finish("accept")

    assert await first == "accept"
    await _wait_for_presented_approval(approval, "queued")
    approval.finish("decline")
    assert await queued == "decline"
    await _wait_for_presented_approval(approval, "following")
    approval.finish("decline")
    assert await following == "decline"


async def _wait_for_presented_approval(approval, approval_id: str) -> None:
    for _ in range(40):
        state = approval.state
        if state is not None and state.presentation.context.approval_id == approval_id:
            return None
        await asyncio.sleep(0)
    raise AssertionError(f"approval was not presented: {approval_id}")


async def _wait_for_pending_count(approval, expected: int) -> None:
    for _ in range(40):
        if approval.pending_count == expected:
            return None
        await asyncio.sleep(0)
    raise AssertionError(f"approval pending count did not reach {expected}")


def _invoke_approval_binding(approval, keys) -> None:
    binding = next(
        item
        for item in approval.key_bindings.bindings
        if item.keys == keys
    )
    binding.handler(None)


def _line_texts(lines) -> list[str]:
    return ["".join(text for _, text in line) for line in lines]



@pytest.mark.parametrize("background", ((0, 0, 0), (255, 255, 255), (128, 128, 128)))
def test_approval_command_tokens_use_readable_spectral_surface_colors(background):
    from frontends.terminal.palette import contrast_ratio
    from frontends.terminal.capabilities import TerminalCapabilities, TerminalTheme
    from frontends.terminal.color_support import TerminalColorLevel, TerminalColorSupport
    from frontends.terminal.identity import TerminalIdentity, TerminalKind

    capabilities = TerminalCapabilities(
        identity=TerminalIdentity(TerminalKind.UNKNOWN, "test"),
        color_support=TerminalColorSupport.fixed(TerminalColorLevel.TRUECOLOR),
        theme=TerminalTheme(background=background),
    )
    style = TuiRuntime(terminal_capabilities=capabilities).screen.application.style
    card = style.get_attrs_for_style_str("class:approval-card")
    fill = tuple(int(card.bgcolor[i:i+2], 16) for i in (0, 2, 4)) if len(card.bgcolor) == 6 else background
    for role in ("head", "flag", "path", "string", "number", "operator"):
        attrs = style.get_attrs_for_style_str(f"class:approval-command-{role}")
        color = tuple(int(attrs.color[i:i+2], 16) for i in (0, 2, 4))
        assert contrast_ratio(color, fill) >= 4.5
        assert not attrs.dim
