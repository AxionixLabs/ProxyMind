# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import re
import typing
import unicodedata

from prompt_toolkit.styles import Style
from prompt_toolkit.utils import get_cwidth

from agent.application.approvals.models import ApprovalDecisionValue
from agent.application.approvals.policy import approval_decision_label
from agent.application.approvals.presentation import (
    ApplyPatchApprovalPresentation,
    ApprovalPresentation,
    ExecApprovalPresentation,
    McpApprovalPresentation,
    RequestPermissionsApprovalPresentation,
    ToolApprovalPresentation,
    ensure_approval_presentation,
)
from agent.ports.presentation import StyledBlock
from frontends.terminal.capabilities import (
    DEGRADED_TERMINAL_CAPABILITIES,
    TerminalCapabilities,
)
from frontends.terminal.renderers.patch import (
    create_diff_render_style_context,
    render_patch_view,
)
from frontends.terminal.styles import (
    COMMAND_FLAG_STYLE,
    COMMAND_HEAD_STYLE,
    COMMAND_NUMBER_STYLE,
    COMMAND_OPERATOR_STYLE,
    COMMAND_PATH_STYLE,
    COMMAND_STRING_STYLE,
)
from frontends.terminal.traces.command_parts import render_command_parts
from frontends.tui.contracts.text import (
    FormattedLine,
    FormattedText,
)
from frontends.tui.rendering.fragments import (
    iter_text_units,
    wrap_formatted_lines,
)
from .keymap import (
    TuiApprovalKeymap,
    TuiRuntimeKeymap,
    approval_decision_shortcut_label,
    primary_binding_label,
)
from .styles import styled_block_fragments
from ..rendering.text_sanitize import sanitize_formatted_text

TUI_APPROVAL_STYLE = Style.from_dict({
    "approval-card": "",
    "approval-question": "bold",
    "approval-context": "dim",
    "approval-field-label": "bold",
    "approval-field-value": "",
    "approval-permission-label": "",
    "approval-permission-value": "bold",
    "approval-meta": "dim",
    "approval-omitted": "dim",
    "approval-footer": "dim",
    "approval-option": "",
    "approval-option-selected": "bold",
    "approval-shortcut": "bold",
    "approval-shortcut-selected": "bold",
    "approval-command": "",
    "approval-command-head": "bold",
    "approval-command-flag": "",
    "approval-command-path": "bold",
    "approval-command-string": "",
    "approval-command-number": "",
    "approval-command-operator": "bold",
    "approval-patch-action": "bold",
    "approval-patch-path": "",
    "approval-patch-count-add": "",
    "approval-patch-count-remove": "",
    "approval-patch-context": "",
    "approval-permission-rule": "",
    "approval-network": "bold",
    "approval-network-host": "",
    "approval-mcp-label": "bold",
    "approval-mcp-value": "",
    "approval-mcp-connector": "",
    "approval-mcp-readonly": "bold",
    "approval-mcp-write": "bold",
    "approval-mcp-destructive": "bold",
    "approval-mcp-unknown": "dim",
    "approval-mcp-prompt": "",
    "approval-mcp-option": "",
    "approval-mcp-option-selected": "",
})


def tui_approval_content_lines(
    decisions: list[ApprovalDecisionValue],
    *,
    approval: ApprovalPresentation | dict[str, typing.Any],
    pending_count: int = 0,
    selected_index: int = 0,
    width: int | None = None,
    max_height: int | None = None,
    keymap: TuiApprovalKeymap | None = None,
) -> list[list[tuple[str, str]]]:
    """按当前可用空间生成审批面板内容行。"""
    approval = ensure_approval_presentation(approval)
    resolved_keymap = keymap or TuiRuntimeKeymap.defaults().approval
    content_width = max(1, int(width or 80))
    prefix: list[list[tuple[str, str]]] = []
    if pending_count and (max_height is None or max_height >= 4):
        key = primary_binding_label(resolved_keymap.next_request).casefold()
        hint = f"{pending_count} approval{'s' if pending_count != 1 else ''} waiting"
        if key:
            hint = f"{hint} · {key} next" if get_cwidth(hint + key) + 8 <= content_width else f"+{pending_count} · {key} next"
        prefix.append(_clip_plain_line(hint, style="class:approval-meta", max_width=content_width))
        if max_height is not None:
            max_height -= 1
    if isinstance(approval, McpApprovalPresentation):
        if source := _approval_agent_source_line(approval, max_width=content_width):
            if max_height is None or max_height >= 4:
                prefix.append(source)
                if max_height is not None:
                    max_height -= 1
        return prefix + _mcp_approval_content_lines(
            approval,
            decisions=decisions,
            selected_index=selected_index,
            max_width=content_width,
            max_height=max_height,
            keymap=resolved_keymap,
        )

    question_lines = _wrap_fragment_line(
        [("class:approval-question", approval.context.prompt)],
        max_width=content_width,
    )

    if source_line := _approval_agent_source_line(
        approval,
        max_width=content_width,
    ):
        question_lines = [*question_lines, source_line]

    command_lines = _approval_operation_lines(
        approval,
        max_width=content_width,
    )

    detail_groups: list[list[list[tuple[str, str]]]] = []

    if (
        not isinstance(approval, McpApprovalPresentation)
        and (environment := _approval_environment(approval))
    ):
        detail_groups.append(
            _approval_permission_field_lines(
                "Environment",
                environment,
                max_width=content_width,
            )
            if isinstance(approval, RequestPermissionsApprovalPresentation)
            else _approval_field_lines(
                "Environment",
                environment,
                max_width=content_width,
            )
        )

    justification = approval.context.justification
    if justification and not isinstance(approval, McpApprovalPresentation):
        detail_groups.append(
            _approval_permission_field_lines(
                "Reason",
                justification,
                max_width=content_width,
            )
            if isinstance(approval, RequestPermissionsApprovalPresentation)
            else _approval_field_lines(
                "Reason",
                justification,
                max_width=content_width,
            )
        )

    if isinstance(approval, RequestPermissionsApprovalPresentation):
        detail_groups.append(_approval_permission_rule_lines(
            approval.summary,
            max_width=content_width,
        ))
    elif (
        isinstance(approval, ExecApprovalPresentation)
        and approval.additional_permissions
    ):
        detail_groups.append(_approval_permission_rule_lines(
            _permission_request_summary(approval.additional_permissions),
            max_width=content_width,
        ))

    option_groups = _approval_option_groups(
        decisions,
        approval=approval,
        selected_index=selected_index,
        max_width=content_width,
        keymap=resolved_keymap,
    )

    cancel_label = next((
        binding.label.casefold()
        for binding in resolved_keymap.decline
        if binding.label == "Esc"
    ), "")
    confirm_label = primary_binding_label(
        resolved_keymap.accept_selected
    ).casefold()
    footer_actions = (
        f"{confirm_label} to confirm" if confirm_label else ""
    )
    if cancel_label:
        footer_actions = (
            f"{footer_actions} or " if footer_actions else ""
        ) + f"{cancel_label} to cancel"

    footer_lines = _wrap_fragment_line(
        [(
            "class:approval-footer",
            f"Press {footer_actions}" if footer_actions else "",
        )],
        max_width=content_width,
    )
    if max_height is not None and len(footer_lines) > 1:
        footer_lines = _compact_footer(confirm_label, cancel_label, content_width)

    return prefix + _fit_approval_sections(
        approval=approval,
        details_key=primary_binding_label(resolved_keymap.expand_details).casefold(),
        decisions=decisions,
        selected_index=selected_index,
        question_lines=question_lines,
        detail_groups=detail_groups,
        command_lines=command_lines,
        option_groups=option_groups,
        footer_lines=footer_lines,
        max_width=content_width,
        max_height=max_height,
    )


def _compact_footer(confirm: str, cancel: str, width: int) -> list[list[tuple[str, str]]]:
    """只显示能够完整放下的快捷键提示，保留用户实际配置的按键。"""
    actions = [(key, action) for key, action in ((confirm, "confirm"), (cancel, "cancel")) if key]
    for hint in (
        " · ".join(f"{key} {action}" for key, action in actions),
        " · ".join(key for key, _ in actions),
    ):
        if hint and get_cwidth(hint) <= width:
            return [[("class:approval-footer", hint)]]
    return []


def _approval_environment(approval: ApprovalPresentation) -> str:
    """生成审批执行环境的展示名称。"""
    return approval.context.environment


def _approval_field_lines(
    label: str,
    value: str,
    *,
    max_width: int
) -> list[list[tuple[str, str]]]:
    """生成带标签且续行对齐的审批说明字段。"""
    return _wrap_prefixed_line(
        ("class:approval-field-label", f"{label}: "),
        [("class:approval-field-value", value)],
        max_width=max_width,
    )


def _approval_permission_rule_lines(
    summary: str,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """生成权限规则摘要行。"""
    return _wrap_prefixed_line(
        ("class:approval-permission-label", "Permission rule: "),
        [("class:approval-permission-rule", summary)],
        max_width=max_width,
    )


def _approval_permission_field_lines(
    label: str,
    value: str,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """生成权限卡片中的原生字段样式。"""
    return _wrap_prefixed_line(
        ("class:approval-permission-label", f"{label}: "),
        [("class:approval-permission-value", value)],
        max_width=max_width,
    )


def _permission_request_summary(permissions: dict[str, typing.Any]) -> str:
    """生成命令审批中附加权限的简要规则。"""
    parts: list[str] = []
    network = permissions.get("network")
    if isinstance(network, dict) and network.get("enabled") is True:
        parts.append("network")

    file_system = permissions.get("file_system")
    if isinstance(file_system, dict):
        for access in ("read", "write"):
            paths = file_system.get(access)
            if isinstance(paths, list) and paths:
                values = ", ".join(str(path) for path in paths)
                parts.append(f"{access} {values}")
        entries = file_system.get("entries")
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                path = str(entry.get("path") or "").strip()
                access = str(entry.get("access") or "").strip().casefold()
                if path and access in {"read", "write", "deny"}:
                    label = "deny read" if access == "deny" else access
                    parts.append(f"{label} {path}")
    return "; ".join(parts) or "additional permissions"


def _approval_agent_source_line(
    approval: ApprovalPresentation,
    *,
    max_width: int,
) -> list[tuple[str, str]]:
    """生成子执行线程审批请求的可信来源行。"""
    agent_id = approval.context.agent_id
    if not agent_id:
        return []

    agent_type = approval.context.agent_type
    return _clip_fragment_line(
        sanitize_formatted_text([(
            "class:approval-meta",
            f"Agent {agent_type} · {agent_id}" if agent_type != agent_id else f"Agent {agent_id}",
        )]),
        max_width=max_width,
    )


def _approval_option_groups(
    decisions: list[ApprovalDecisionValue],
    *,
    approval: ApprovalPresentation,
    selected_index: int,
    max_width: int,
    keymap: TuiApprovalKeymap,
) -> list[list[list[tuple[str, str]]]]:
    """生成可按选项整体压缩的审批选项行。"""
    groups: list[list[list[tuple[str, str]]]] = []

    for index, decision in enumerate(decisions, start=1):
        active = index - 1 == selected_index
        label_style = (
            "class:approval-option-selected"
            if active
            else "class:approval-option"
        )
        shortcut_style = (
            "class:approval-shortcut-selected"
            if active
            else "class:approval-shortcut"
        )

        prefix = (f"{label_style} nodim", f"{'›' if active else ' '} {index}. ")

        body = _decision_parts(
            decision,
            approval=approval,
            label_style=label_style,
            shortcut_style=shortcut_style,
            keymap=keymap,
        )
        groups.append(_wrap_prefixed_line(
            prefix,
            body,
            max_width=max_width,
        ))

    return groups


def _approval_operation_lines(
    approval: ApprovalPresentation,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """按审批展示类型生成卡片操作区域。"""
    if isinstance(approval, ApplyPatchApprovalPresentation):
        return _patch_approval_card_lines(approval, max_width=max_width)
    if isinstance(approval, ExecApprovalPresentation):
        return _exec_approval_card_lines(approval, max_width=max_width)
    if isinstance(approval, RequestPermissionsApprovalPresentation):
        return []
    if isinstance(approval, McpApprovalPresentation):
        return []
    return _tool_approval_card_lines(approval, max_width=max_width)


def _exec_approval_card_lines(
    approval: ExecApprovalPresentation,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """生成命令类审批卡片中的操作行。"""
    if approval.context.kind == "network_access" and approval.network_target:
        return _network_target_lines(
            approval.network_target,
            max_width=max_width,
        )
    if approval.commands:
        return _single_command_lines(approval.commands[0], max_width=max_width)
    return _approval_summary_lines(approval.summary, max_width=max_width)


def _network_target_lines(
    target: str,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """生成网络审批卡片中的协议和目标主机行。"""
    if get_cwidth("Network target: " + target) > max_width:
        return _wrap_fragment_line([("class:approval-network-host", target)], max_width=max_width)
    return _wrap_prefixed_line(
        ("class:approval-network", "Network target: "),
        [("class:approval-network-host", target)],
        max_width=max_width,
    )


def _tool_approval_card_lines(
    approval: ToolApprovalPresentation,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """生成未细分工具审批卡片中的操作行。"""
    if approval.operations:
        return _single_command_lines(approval.operations[0], max_width=max_width)
    return _approval_summary_lines(approval.summary, max_width=max_width)


def _mcp_approval_detail_lines(
    approval: McpApprovalPresentation,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """为详情页生成完整的脱敏 MCP 工具审批字段。"""
    groups = [
        _mcp_field_lines("Server", approval.server, max_width=max_width),
        _mcp_field_lines("Tool", approval.tool_name, max_width=max_width),
    ]
    if approval.title:
        groups.append(_mcp_field_lines("Title", approval.title, max_width=max_width))
    if approval.description:
        groups.append(_mcp_field_lines(
            "Description",
            approval.description,
            max_width=max_width,
        ))
    groups.append(_mcp_argument_lines(approval, max_width=max_width))
    groups.append(_mcp_field_lines(
        "Risk",
        approval.risk,
        value_style=_mcp_risk_style(approval.risk),
        max_width=max_width,
    ))
    groups.append(_mcp_field_lines(
        "Connector",
        approval.connector,
        value_style=(
            "class:approval-mcp-connector"
            if approval.source_verified
            else "class:approval-mcp-unknown"
        ),
        max_width=max_width,
    ))
    groups.append(_mcp_field_lines(
        "Account",
        approval.account,
        value_style=(
            "class:approval-mcp-connector"
            if approval.account != "unverified"
            else "class:approval-mcp-unknown"
        ),
        max_width=max_width,
    ))
    if approval.context.justification:
        groups.append(_mcp_field_lines(
            "Reason",
            approval.context.justification,
            max_width=max_width,
        ))
    if approval.context.environment:
        groups.append(_mcp_field_lines(
            "Environment",
            approval.context.environment,
            max_width=max_width,
        ))
    return [line for group in groups for line in group]


def _mcp_approval_content_lines(
    approval: McpApprovalPresentation,
    *,
    decisions: list[ApprovalDecisionValue],
    selected_index: int,
    max_width: int,
    max_height: int | None,
    keymap: TuiApprovalKeymap,
) -> list[list[tuple[str, str]]]:
    """按单字段选择表单展示 MCP 目标、三项参数和带说明的决策。"""
    header = _wrap_fragment_line(
        [("class:approval-meta", "Field 1/1")], max_width=max_width,
    )
    prompt = _wrap_fragment_line(
        [("class:approval-mcp-prompt", approval.context.prompt)], max_width=max_width,
    )
    # 使用规范等价文本，避免原生控制台按分解码点占位而吞掉行尾。
    params = [
        line
        for argument in approval.arguments[:3]
        for line in _wrap_fragment_line(
            [("class:approval-mcp-prompt", unicodedata.normalize("NFC", f"{argument.name}: {argument.summary}"))],
            max_width=max_width,
        )
    ]
    confirm = primary_binding_label(keymap.accept_selected).casefold()
    cancel = next((binding.label.casefold() for binding in keymap.decline if binding.label == "Esc"), "")
    details = primary_binding_label(keymap.expand_details).casefold()
    footer = _wrap_fragment_line(
        [("class:approval-footer", " | ".join(
            value for value in (
                f"{details} details" if details and approval.arguments else "",
                f"{confirm} to submit" if confirm else "",
                f"{cancel} to cancel" if cancel else "",
            ) if value
        ))], max_width=max_width,
    )
    groups = _mcp_option_groups(decisions, selected_index=selected_index, max_width=max_width)
    options = [line for group in groups for line in group]
    full = [[], *header, *prompt, *([[], *params, []] if params else []), *options, [], *footer, []]
    if max_height is None or len(full) <= max_height:
        return full

    # 高度不足时先收起选项说明；目标问句和可选决定优先于参数摘要。
    height = max(1, max_height)
    options = _compact_options(
        decisions, _mcp_option_groups(
            decisions, selected_index=selected_index, max_width=max_width, descriptions=False,
        ), max_width=max_width,
    )
    show_details = bool(params and details and height >= 4)
    if height <= len(options) and not show_details:
        return _visible_options(options, selected_index, height)
    if len(footer) > 1 and not (params and details):
        footer = _compact_footer(confirm, cancel, max_width)
    if len(prompt) + len(options) + bool(params) + bool(params and details) > height:
        prompt = _wrap_fragment_line(
            [("class:approval-mcp-prompt", f"{approval.server} · {approval.tool_name}")], max_width=max_width,
        )
        header = []
        if len(prompt) + len(options) > height and not show_details:
            target = _truncate_text_lines(prompt, budget=min(2, height - 1), max_width=max_width)
            return [*target, *_visible_options(options, selected_index, height - len(target))]
    if show_details:
        # 让参数和详情入口各占至少一行，决定列表按选中项滚动。
        if len(prompt) + len(options) + 2 > height:
            target = _truncate_text_lines(prompt, budget=min(2, height - 3), max_width=max_width)
            count = max(1, height - len(target) - 1 - min(len(params), 2))
            choices = _visible_options(options, selected_index, count)
            preview = _truncate_text_lines(params, budget=height - len(target) - len(choices) - 1, max_width=max_width)
            hint = f"↑↓ {selected_index + 1}/{len(options)} · {details}" if count < len(options) else f"{details} details"
            if get_cwidth(hint) > max_width:
                hint = details
            return [*target, *preview, *choices, _clip_plain_line(hint, style="class:approval-footer", max_width=max_width)]
        if len(footer) + len(options) + len(prompt) + len(params) > height or len(approval.arguments) > 3:
            footer = [_clip_plain_line(f"{details} details", style="class:approval-footer", max_width=max_width)]
    footer = footer if len(footer) + len(options) + len(prompt) + 1 <= height else []
    budget = height - len(options) - len(footer)
    header = header if len(header) + len(prompt) + bool(params) <= budget else []
    question = _truncate_text_lines(prompt, budget=budget - len(header), max_width=max_width)
    params = _truncate_text_lines(params, budget=budget - len(header) - len(question), max_width=max_width)
    return [*header, *question, *params, *options, *footer]


def _mcp_option_groups(
    decisions: list[ApprovalDecisionValue],
    *,
    selected_index: int,
    max_width: int,
    descriptions: bool = True,
) -> list[list[list[tuple[str, str]]]]:
    """对齐 MCP 选项的标签列和说明列，窄窗口允许说明换行。"""
    labels = [approval_decision_label(decision, kind="mcp_tool_call") for decision in decisions]
    label_width = max((get_cwidth(label) for label in labels), default=0)
    explanation = {
        "accept": "Run the tool and continue.",
        "acceptForSession": "Run the tool and remember this choice for this session.",
        "acceptAndRemember": "Run the tool and remember this choice for future tool calls.",
        "decline": "Continue without running the tool.",
        "cancel": "Cancel this tool call",
    }
    groups: list[list[list[tuple[str, str]]]] = []
    for index, (decision, label) in enumerate(zip(decisions, labels), start=1):
        active = index - 1 == selected_index
        style = "class:approval-mcp-option-selected" if active else "class:approval-mcp-option"
        prefix = f"{'›' if active else ' '} {index}. "
        description = explanation.get(decision, "") if descriptions else ""
        if description and max_width - len(prefix) - label_width - 2 >= 16:
            lead = prefix + label + " " * (label_width - get_cwidth(label) + 2)
            group = _wrap_prefixed_line((style, lead), [(style, description)], max_width=max_width)
        else:
            group = _wrap_prefixed_line((style, prefix), [(style, label)], max_width=max_width)
            if description:
                group.extend(_wrap_prefixed_line((style, " " * len(prefix)), [(style, description)], max_width=max_width))
        groups.append(group)
    return groups


def _mcp_field_lines(
    label: str,
    value: str,
    *,
    max_width: int,
    value_style: str = "class:approval-mcp-value",
) -> list[list[tuple[str, str]]]:
    """生成 MCP 卡片中带蓝色标签和稳定续行缩进的字段。"""
    return _wrap_prefixed_line(
        ("class:approval-mcp-label", f"{label}: "),
        [(value_style, value)],
        max_width=max_width,
    )


def _mcp_argument_lines(
    approval: McpApprovalPresentation,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """生成 MCP 参数字段、折叠标记和截断说明。"""
    label = f"Arguments ({approval.argument_count}): "
    if not approval.arguments:
        value = "unknown" if approval.degraded else "none"
        return _wrap_prefixed_line(
            ("class:approval-mcp-label", label),
            [(
                "class:approval-mcp-unknown"
                if approval.degraded
                else "class:approval-mcp-value",
                value,
            )],
            max_width=max_width,
        )

    lines = _wrap_fragment_line(
        [("class:approval-mcp-label", label.rstrip())],
        max_width=max_width,
    )
    for argument in approval.arguments:
        lines.extend(_wrap_prefixed_line(
            ("class:approval-mcp-value", f"  {argument.name}: "),
            [("class:approval-mcp-value", argument.value)],
            max_width=max_width,
        ))
    if approval.omitted_arguments:
        lines.extend(_wrap_fragment_line(
            [(
                "class:approval-mcp-unknown",
                f"  … +{approval.omitted_arguments} more",
            )],
            max_width=max_width,
        ))
    elif approval.arguments_truncated:
        lines.extend(_wrap_fragment_line(
            [("class:approval-mcp-unknown", "  … display truncated")],
            max_width=max_width,
        ))
    return lines


def _mcp_risk_style(risk: str) -> str:
    """返回 MCP 风险等级对应的语义样式 Token。"""
    return {
        "read-only": "class:approval-mcp-readonly",
        "external write": "class:approval-mcp-write",
        "open-world": "class:approval-mcp-write",
        "destructive": "class:approval-mcp-destructive",
    }.get(risk, "class:approval-mcp-unknown")


def _approval_summary_lines(
    summary: str,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """生成没有具体操作内容时的审批摘要。"""
    return _wrap_prefixed_line(
        ("class:approval-context", "$ "),
        _command_parts(summary),
        max_width=max_width,
    )


def approval_command_pager_lines(
    approval: ApprovalPresentation | dict[str, typing.Any],
    *,
    terminal_capabilities: TerminalCapabilities = DEGRADED_TERMINAL_CAPABILITIES,
) -> tuple[FormattedLine, ...]:
    """生成审批请求全屏预览所需的完整格式化行。"""
    approval = ensure_approval_presentation(approval)
    if isinstance(approval, ApplyPatchApprovalPresentation):
        return approval_patch_pager_lines(
            approval,
            terminal_capabilities=terminal_capabilities,
        )

    if isinstance(approval, McpApprovalPresentation):
        return tuple(
            tuple(line)
            for line in _mcp_approval_detail_lines(approval, max_width=120)
        )

    if isinstance(approval, RequestPermissionsApprovalPresentation):
        commands = (approval.summary,)
    else:
        commands = (
            approval.commands
            if isinstance(approval, ExecApprovalPresentation)
            else approval.operations
        )
    if not commands:
        commands = (approval.summary,)

    lines: list[FormattedLine] = []
    for command_index, command in enumerate(commands):
        if command_index:
            lines.append(())
        for raw_line in _command_raw_lines(command):
            parts = tuple(_command_parts(raw_line))
            lines.append(parts or (("class:approval-command", ""),))
    return tuple(lines)


def approval_pager_title(
    approval: ApprovalPresentation | dict[str, typing.Any],
) -> str:
    """返回审批全屏页面的操作标题。"""
    approval = ensure_approval_presentation(approval)
    if isinstance(approval, ApplyPatchApprovalPresentation):
        return "P A T C H"
    if isinstance(approval, McpApprovalPresentation):
        return "M C P"
    if isinstance(approval, RequestPermissionsApprovalPresentation):
        return "A C C E S S"
    return "E X E C"


def approval_patch_pager_lines(
    approval: ApplyPatchApprovalPresentation | dict[str, typing.Any],
    *,
    terminal_capabilities: TerminalCapabilities = DEGRADED_TERMINAL_CAPABILITIES,
) -> tuple[FormattedLine, ...]:
    """生成补丁审批全屏页面的结构化差异行。"""
    presentation = ensure_approval_presentation(approval)
    if not isinstance(presentation, ApplyPatchApprovalPresentation):
        raise TypeError("patch pager requires an apply_patch approval")
    approval = presentation
    view = approval.patch_view
    if view is None or not view.files:
        return _raw_patch_pager_lines(approval)

    block = render_patch_view(
        view,
        terminal_width=None,
        style_context=create_diff_render_style_context(
            terminal_capabilities
        ),
    )
    lines = _styled_block_lines(block)
    return lines or _raw_patch_pager_lines(approval)


def _patch_approval_card_lines(
    approval: ApplyPatchApprovalPresentation,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """生成底部审批卡中的补丁文件摘要。"""
    view = approval.patch_view
    if view is None or not view.files:
        return _single_patch_lines(approval.patch, max_width=max_width)

    lines: list[list[tuple[str, str]]] = []
    for index, file in enumerate(view.files):
        path = file.new_path or file.old_path
        action = {
            "add": "Added",
            "delete": "Deleted",
            "rename": "Renamed",
        }.get(file.action, "Edited")
        lines.extend(_wrap_fragment_line(
            _patch_file_summary_fragments(
                action,
                path,
                added=file.added,
                removed=file.removed,
            ),
            max_width=max_width,
        ))
        if index < len(view.files) - 1:
            lines.append([])
    return lines


def _patch_file_summary_fragments(
    action: str,
    path: str,
    *,
    added: int,
    removed: int,
) -> list[tuple[str, str]]:
    """生成补丁卡片中的动作、路径和增删统计片段。"""
    return [
        ("class:approval-patch-action", action),
        ("class:approval-patch-context", " "),
        ("class:approval-patch-path", path),
        ("class:approval-patch-context", " ("),
        ("class:approval-patch-count-add", f"+{added}"),
        ("class:approval-patch-context", " "),
        ("class:approval-patch-count-remove", f"-{removed}"),
        ("class:approval-patch-context", ")"),
    ]


def _styled_block_lines(block: StyledBlock) -> tuple[FormattedLine, ...]:
    """把结构化补丁渲染块拆分为静态页面可用的格式化行。"""
    rows: list[list[tuple[str, str]]] = [[]]
    for style, text in styled_block_fragments(block):
        chunks = str(text).split("\n")
        for index, chunk in enumerate(chunks):
            if chunk:
                rows[-1].append((style, chunk))
            if index < len(chunks) - 1:
                rows.append([])
    return tuple(tuple(row) for row in rows)


def _raw_patch_pager_lines(
    approval: ApplyPatchApprovalPresentation,
) -> tuple[FormattedLine, ...]:
    """生成没有结构化预览时的原始补丁页面行。"""
    return tuple(
        tuple(_command_parts(raw_line)) or (("class:approval-command", ""),)
        for raw_line in _command_raw_lines(approval.patch)
    )


def _single_patch_lines(
    patch: typing.Any,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """把补丁正文转换为多行审批预览。"""
    raw_lines = _command_raw_lines(patch)
    lines: list[list[tuple[str, str]]] = []
    for raw_line in raw_lines:
        lines.extend(_wrap_prefixed_line(
            ("class:approval-context", "  "),
            [("class:approval-command", raw_line)],
            max_width=max_width,
        ))
    return lines


def _single_command_lines(
    command: typing.Any,
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """把单项命令转换为多行审批预览。"""
    raw_lines = _command_raw_lines(command)

    lines: list[list[tuple[str, str]]] = []

    for index, raw_line in enumerate(raw_lines):
        lines.extend(_wrap_prefixed_line(
            (
                "class:approval-context",
                "$ " if index == 0 else "  ",
            ),
            _command_parts(raw_line),
            max_width=max_width,
        ))

    return lines


def _command_raw_lines(command: typing.Any) -> list[str]:
    """保留命令预览中的原始换行。"""
    if isinstance(command, (list, tuple)):
        text = " ".join(str(item) for item in command)
    else:
        text = str(command or "").strip()
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[-1]:
        lines.pop()
    return lines or [""]


def _command_parts(command: str) -> list[tuple[str, str]]:
    """把命令片段映射为浅色审批面板样式。"""
    styles = {
        COMMAND_HEAD_STYLE: "class:approval-command-head",
        COMMAND_FLAG_STYLE: "class:approval-command-flag",
        COMMAND_PATH_STYLE: "class:approval-command-path",
        COMMAND_STRING_STYLE: "class:approval-command-string",
        COMMAND_NUMBER_STYLE: "class:approval-command-number",
        COMMAND_OPERATOR_STYLE: "class:approval-command-operator",
    }
    return [
        (styles.get(part.style, "class:approval-command"), part.text)
        for part in render_command_parts(command)
        if part.text
    ]


def _compact_path(path: str, width: int) -> str:
    """从文件名向前保留完整字符，明确标出省略的路径。"""
    if get_cwidth(path) <= width:
        return path
    suffix: list[str] = []
    room = width - 1
    for unit in reversed(list(iter_text_units(path))):
        room -= get_cwidth(unit)
        if room < 0:
            break
        suffix.append(unit)
    tail = "".join(reversed(suffix))
    separator = re.search(r"[/\\]", tail)
    return "…" + (tail[separator.start():] if separator else tail)


def _patch_changes(approval: ApplyPatchApprovalPresentation) -> typing.Iterator[tuple[str, str]]:
    """从结构化预览或内核补丁中按顺序读取文件动作和实际改动。"""
    view = approval.patch_view
    if view and view.files:
        actions = {"update": "Edit", "add": "Add", "delete": "Delete", "rename": "Move"}
        for file in view.files:
            yield actions[file.action], file.new_path or file.old_path
            for hunk in file.hunks:
                for entry in hunk.lines:
                    if entry.kind != "context":
                        yield ("+" if entry.kind == "add" else "-"), entry.text
        return

    actions = {"Update File": "Edit", "Add File": "Add", "Delete File": "Delete", "Move to": "Move"}
    for line in _command_raw_lines(approval.patch):
        header = re.fullmatch(r"\*\*\* (Update File|Add File|Delete File|Move to): (.+)", line)
        if header:
            yield actions[header[1]], header[2]
        elif line.startswith(("+", "-")):
            yield line[0], line[1:]


def _compact_patch(approval: ApplyPatchApprovalPresentation, width: int) -> list[FormattedText]:
    """优先展示文件名和增删行，完整路径和上下文保留在详情页。"""
    rows: list[FormattedText] = []
    for action, text in _patch_changes(approval):
        if action in {"+", "-"}:
            style = "class:approval-patch-count-add" if action == "+" else "class:approval-patch-count-remove"
            rows.extend(wrap_formatted_lines(sanitize_formatted_text([(style, action + text)]), width=width))
        else:
            prefix = action + " "
            path = "".join(part for _, part in sanitize_formatted_text([("", text)]))
            rows.extend(_wrap_fragment_line([
                ("class:approval-patch-action", prefix),
                ("class:approval-patch-path", _compact_path(path, width - len(prefix))),
            ], max_width=width))
    return rows or _single_patch_lines(approval.patch, max_width=width)


def _compact_review(
    approval: ApplyPatchApprovalPresentation | ExecApprovalPresentation | RequestPermissionsApprovalPresentation,
    options: list[FormattedText],
    details: list[list[FormattedText]],
    footer: list[FormattedText],
    *,
    selected: int,
    width: int,
    height: int,
    details_key: str,
) -> list[FormattedText]:
    """窄屏先分配操作预览，再填入说明与留白。选择变化只滚动选项。"""
    if isinstance(approval, ApplyPatchApprovalPresentation):
        title = "Apply edits?"
        rows = _compact_patch(approval, width)
    elif isinstance(approval, RequestPermissionsApprovalPresentation):
        title = "Grant access?"
        details = details[:-1]  # The rule itself is the preview.
        rows = _wrap_fragment_line(
            [("class:approval-permission-rule", approval.summary)], max_width=width,
        )
    else:
        title = "Run command?"
        rows = []
        for command in approval.commands:
            for index, raw in enumerate(_command_raw_lines(command)):
                prefix = ("class:approval-context", "$ " if index == 0 else "  ")
                rows.extend(wrap_formatted_lines(
                    sanitize_formatted_text([prefix, *_command_parts(raw)]), width=width,
                ))

    # 至少保留一项可操作的决定。短窗口只滚动实际选项，编号及按键保持不变。
    source = _approval_agent_source_line(approval, max_width=width)
    available = height - 1 - int(bool(source))
    reserved = min(len(options), 2) if width < 24 else len(options)
    preview_height = min(len(rows), max(1, available - reserved))
    choices = _visible_options(options, selected, min(len(options), available - preview_height))
    if len(choices) < len(options):
        title = f"↑↓ {selected + 1}/{len(options)}"
    heading = title
    if details_key:
        for label in (f"{title}  ·  {details_key} details", f"{title} · {details_key}", f"{details_key} details"):
            if get_cwidth(label) <= width:
                heading = label
                break
    header = [_clip_plain_line(heading, style="class:approval-question", max_width=width)]
    if source:
        header.append(source)
    spare = available - preview_height - len(choices)
    for group in details:
        if len(group) <= spare:
            header.extend(group)
            spare -= len(group)
    if isinstance(approval, RequestPermissionsApprovalPresentation) and 1 < preview_height < len(rows):
        safe_rule = "".join(text for _, text in sanitize_formatted_text([("", approval.summary)]))
        rows = rows[:preview_height - 1] + [[("class:approval-permission-rule", _compact_path(safe_rule, width))]]
    elif preview_height < len(rows):
        last = preview_height - 1
        rows = rows[:last] + [_line_with_suffix(
            rows[last], suffix=" …", suffix_style="class:approval-omitted", max_width=width,
        )]
    hint = footer if len(footer) <= spare else []
    spare -= len(hint)
    if spare >= 2 + int(bool(hint)):
        return _assemble_approval_sections(
            question_lines=header, detail_lines=[], command_lines=rows, option_lines=choices,
            footer_lines=hint, padding=False, gaps=True,
        )
    return [*header, *rows, *([[]] if spare else []), *choices, *hint]


def _fit_approval_sections(
    *,
    approval: ApprovalPresentation,
    details_key: str,
    decisions: list[ApprovalDecisionValue],
    selected_index: int,
    question_lines: list[list[tuple[str, str]]],
    detail_groups: list[list[list[tuple[str, str]]]],
    command_lines: list[list[tuple[str, str]]],
    option_groups: list[list[list[tuple[str, str]]]],
    footer_lines: list[list[tuple[str, str]]],
    max_width: int,
    max_height: int | None
) -> list[list[tuple[str, str]]]:
    """按高度预算组合询问、命令和审批选项。"""
    full = _approval_sections(
        question_lines,
        detail_groups,
        command_lines,
        option_groups,
        footer_lines,
    )
    if max_height is None:
        return full

    height = max(1, int(max_height))
    if len(full) <= height:
        return full

    if max_width >= 8 and height >= 4 and (
        isinstance(approval, ApplyPatchApprovalPresentation)
        or (isinstance(approval, RequestPermissionsApprovalPresentation) and get_cwidth(approval.summary) > max_width)
        or (
            max_width <= 52 and isinstance(approval, ExecApprovalPresentation) and approval.context.kind == "command"
            and approval.commands and not approval.additional_permissions
        )
    ):
        return _compact_review(
            approval, _compact_options(decisions, option_groups, max_width=max_width),
            detail_groups, footer_lines, selected=selected_index, width=max_width,
            height=height, details_key=details_key,
        )

    options = [line for group in option_groups for line in group]

    if max_width < 40 and not approval.context.agent_id:
        question = {
            "command": "Run command?",
            "apply_patch": "Apply edits?",
            "write_stdin": "Send input?",
            "request_permissions": "Grant access?",
            "network_access": "Network access?",
        }.get(approval.context.kind)
        if question and get_cwidth(question) <= max_width:
            question_lines = [[("class:approval-question", question)]]

    # 网络目标需要折行时，先释放分隔空白，再滚动选项，保证域名和端口可核对。
    target_rows = min(3, len(command_lines)) if approval.context.kind == "network_access" else 1
    minimum_text_rows = 1 + target_rows
    if (isinstance(approval, RequestPermissionsApprovalPresentation)
            or len(options) + minimum_text_rows > height
            or (max_width < 32 and len(options) > len(option_groups))):
        options = _compact_options(decisions, option_groups, max_width=max_width)
        if isinstance(approval, RequestPermissionsApprovalPresentation):
            # 权限范围在窄屏上也属于操作目标，不能随可选的说明一起收起。
            detail_groups = detail_groups[:-1]
            rule = approval.summary
            if len(options) + 2 > height and get_cwidth(f"Grant {rule}?") <= max_width:
                rule = f"Grant {rule}?"
            command_lines = _wrap_fragment_line(
                [("class:approval-permission-rule", rule)], max_width=max_width,
            )
        if len(options) + minimum_text_rows > height:
            target = _truncate_text_lines(
                command_lines or question_lines, budget=min(max(2, target_rows), height - 1), max_width=max_width,
            )
            return [*target, *_visible_options(options, selected_index, height - len(target))]

    compact_details = [
        line
        for group in detail_groups
        for line in group
    ]

    variants = (
        (True, True, True),
        (False, True, True),
        (False, False, True),
        (False, False, False),
    )

    layout: tuple[
        bool,
        bool,
        bool,
        bool,
        list[list[tuple[str, str]]],
    ] = (False, False, False, False, [])
    found_layout = False

    for include_details in (bool(compact_details), False):
        detail_min = min(2, len(compact_details)) if include_details else 0
        for padding, include_footer, gaps in variants:
            footer = footer_lines[:1] if include_footer else []
            gap_count = _approval_gap_count(
                has_details=include_details,
                has_options=bool(options),
                has_footer=bool(footer),
                gaps=gaps,
            )
            minimum = (
                minimum_text_rows
                + detail_min
                + len(options)
                + len(footer)
                + gap_count
                + _approval_padding_count(
                padding=padding,
                has_footer=bool(footer),
            )
            )
            if minimum <= height:
                layout = (
                    padding,
                    bool(footer),
                    gaps,
                    include_details,
                    [],
                )
                found_layout = True
                break
        if found_layout:
            break

    padding, include_footer, gaps, include_details, _unused = layout

    footer = footer_lines[:1] if include_footer else []

    gap_count = _approval_gap_count(
        has_details=include_details,
        has_options=bool(options),
        has_footer=bool(footer),
        gaps=gaps,
    )
    fixed_height = (
        len(options)
        + len(footer)
        + gap_count
        + _approval_padding_count(
        padding=padding,
        has_footer=bool(footer),
    )
    )
    text_budget = max(2, height - fixed_height)

    details: list[list[tuple[str, str]]] = []
    if include_details:
        detail_budget = min(
            len(compact_details),
            4,
            max(0, text_budget - minimum_text_rows),
        )
        details = _truncate_text_lines(
            compact_details,
            budget=detail_budget,
            max_width=max_width,
        )

    question_command_budget = max(2, text_budget - len(details))

    question_budget = min(
        len(question_lines),
        max(1, min(3, question_command_budget - target_rows)),
    )

    command_budget = max(1, question_command_budget - question_budget)

    question = _truncate_text_lines(
        question_lines,
        budget=question_budget,
        max_width=max_width,
    )
    command = _truncate_command_lines(
        command_lines,
        budget=command_budget,
        max_width=max_width,
    )

    return _assemble_approval_sections(
        question_lines=question,
        detail_lines=details,
        command_lines=command,
        option_lines=options,
        footer_lines=footer,
        padding=padding,
        gaps=gaps,
    )


def _approval_gap_count(
    *,
    has_details: bool,
    has_options: bool,
    has_footer: bool,
    gaps: bool
) -> int:
    """计算压缩布局中的 section 间隔行数。"""
    if not gaps:
        return 0
    return 1 + int(has_details) + int(has_options) + int(has_footer)


def _approval_padding_count(*, padding: bool, has_footer: bool) -> int:
    """计算卡片首尾留白占用的行数。"""
    if not padding:
        return 0
    return 1 if has_footer else 2


def _approval_sections(
    question_lines: list[list[tuple[str, str]]],
    detail_groups: list[list[list[tuple[str, str]]]],
    command_lines: list[list[tuple[str, str]]],
    option_groups: list[list[list[tuple[str, str]]]],
    footer_lines: list[list[tuple[str, str]]]
) -> list[list[tuple[str, str]]]:
    """组合不受高度限制的审批内容。"""
    details: list[list[tuple[str, str]]] = []
    for group in detail_groups:
        if details:
            details.append([])
        details.extend(group)

    return _assemble_approval_sections(
        question_lines=question_lines,
        detail_lines=details,
        command_lines=command_lines,
        option_lines=[line for group in option_groups for line in group],
        footer_lines=footer_lines,
        padding=True,
        gaps=True,
    )


def _assemble_approval_sections(
    *,
    question_lines: list[list[tuple[str, str]]],
    detail_lines: list[list[tuple[str, str]]],
    command_lines: list[list[tuple[str, str]]],
    option_lines: list[list[tuple[str, str]]],
    footer_lines: list[list[tuple[str, str]]],
    padding: bool,
    gaps: bool
) -> list[list[tuple[str, str]]]:
    """按确定的留白策略组装审批卡片。"""
    lines: list[list[tuple[str, str]]] = [[]] if padding else []
    lines.extend(question_lines)

    if gaps:
        lines.append([])
    if detail_lines:
        lines.extend(detail_lines)
        if gaps:
            lines.append([])

    lines.extend(command_lines)
    if option_lines:
        if gaps:
            lines.append([])
        lines.extend(option_lines)

    if footer_lines:
        if gaps:
            lines.append([])
        lines.extend(footer_lines)
    elif padding:
        lines.append([])

    return lines


def _truncate_command_lines(
    lines: list[list[tuple[str, str]]],
    *,
    budget: int,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """截断命令显示行，并在空间允许时同时保留头尾。"""
    limit = max(1, int(budget))

    if len(lines) <= limit:
        return lines
    if limit == 1:
        return [_line_with_suffix(
            lines[0],
            suffix=" …",
            suffix_style="class:approval-omitted",
            max_width=max_width,
        )]

    payload = limit - 1
    head_count = max(1, (payload + 1) // 2)
    tail_count = max(0, payload - head_count)
    omitted = len(lines) - head_count - tail_count
    noun = "line" if omitted == 1 else "lines"

    marker = _clip_plain_line(
        f"  … {omitted} display {noun} omitted",
        style="class:approval-omitted",
        max_width=max_width,
    )

    tail = lines[-tail_count:] if tail_count else []
    return [*lines[:head_count], marker, *tail]


def _truncate_text_lines(
    lines: list[list[tuple[str, str]]],
    *,
    budget: int,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """把普通文本行截断到预算，并在末行标出省略。"""
    limit = max(0, int(budget))
    if len(lines) <= limit:
        return lines
    if limit <= 0:
        return []

    kept = lines[:limit]

    kept[-1] = _line_with_suffix(
        kept[-1],
        suffix=" …",
        suffix_style=kept[-1][-1][0] if kept[-1] else "",
        max_width=max_width,
    )
    return kept


def _visible_options(
    options: list[list[tuple[str, str]]],
    selected_index: int,
    height: int,
) -> list[list[tuple[str, str]]]:
    """极短窗口按实际选中项滚动，保留原有编号和按键映射。"""
    start = min(max(0, selected_index - height + 1), max(0, len(options) - height))
    return options[start:start + height]


def _compact_options(
    decisions: list[ApprovalDecisionValue],
    groups: list[list[list[tuple[str, str]]]],
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """压缩长选项时优先显示有效期与授权类型，避免多个决定只剩相同前缀。"""
    labels = {
        "accept": ("Allow once", "Once"),
        "acceptForSession": ("Allow for this session", "Session"),
        "acceptAndRemember": ("Always allow", "Always"),
        "acceptWithExecpolicyAmendment": ("Always allow prefix", "Save prefix", "Always"),
        "applyNetworkPolicyAmendment": ("Always allow host", "Always"),
        "denyWithNetworkPolicyAmendment": ("Always block host", "Block host", "Block"),
        "grantForTurn": ("Allow for this turn", "This turn", "Turn"),
        "grantForTurnWithStrictAutoReview": ("Turn with strict review", "Strict turn", "Strict"),
        "grantForSession": ("Allow for this session", "Session"),
        "decline": ("Deny",),
        "cancel": ("Cancel",),
    }
    options: list[list[tuple[str, str]]] = []
    for index, (decision, group) in enumerate(zip(decisions, groups, strict=True), start=1):
        style, prefix = group[0][0]
        if max_width < 12:
            prefix = f"{prefix[0]}{index} "
        if len(group) == 1:
            options.append([(style, prefix), *group[0][1:]])
            continue
        choices = labels[decision]
        room = max_width - get_cwidth(prefix)
        label = next((choice for choice in choices if get_cwidth(choice) <= room), choices[-1])
        options.append(_clip_fragment_line([(style, prefix), (group[0][1][0], label)], max_width=max_width))
    return options


def _wrap_prefixed_line(
    prefix: tuple[str, str],
    body: list[tuple[str, str]],
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """按固定前缀宽度换行，并让续行正文保持对齐。"""
    prefix_width = max(0, get_cwidth(prefix[1]))
    body_width = max(1, max_width - prefix_width)
    body_lines = _wrap_fragment_line(body, max_width=body_width)
    continuation = (prefix[0], " " * prefix_width)

    return [
        [prefix if index == 0 else continuation, *line]
        for index, line in enumerate(body_lines)
    ]


def _wrap_fragment_line(
    parts: list[tuple[str, str]],
    *,
    max_width: int,
) -> list[list[tuple[str, str]]]:
    """按终端显示宽度换行格式化片段。"""
    parts = sanitize_formatted_text(parts)
    limit = max(1, int(max_width))
    lines: list[list[tuple[str, str]]] = []
    current: list[tuple[str, str]] = []
    used: int = 0

    for style, text in parts:
        for token in re.findall(r"\s+|\S+", str(text)):
            token_width = max(0, get_cwidth(token))
            if token.isspace():
                if used and used + token_width > limit:
                    current, used = _flush_wrapped_line(lines, current)
                    continue
                if not used and lines:
                    continue
                current.append((style, token))
                used += token_width
                continue

            if (
                used
                and used + token_width > limit
                and (token_width <= limit or used >= limit)
            ):
                current, used = _flush_wrapped_line(lines, current)

            remaining = token
            while remaining:
                available = max(1, limit - used)
                chunk, remaining = _take_display_width(remaining, available)
                if not chunk:
                    chunk, remaining = remaining[0], remaining[1:]
                current.append((style, chunk))
                used += max(0, get_cwidth(chunk))
                if remaining:
                    current, used = _flush_wrapped_line(lines, current)

    if current or not lines:
        _flush_wrapped_line(lines, current)
    return lines


def _flush_wrapped_line(
    lines: list[list[tuple[str, str]]],
    current: list[tuple[str, str]]
) -> tuple[list[tuple[str, str]], int]:
    """提交当前换行片段并返回空的累积状态。"""
    lines.append(_trim_trailing_space(current))
    return [], 0


def _line_with_suffix(
    line: list[tuple[str, str]],
    *,
    suffix: str,
    suffix_style: str,
    max_width: int
) -> list[tuple[str, str]]:
    """裁剪单行并追加可见的省略标记。"""
    suffix_width = max(0, get_cwidth(suffix))
    body_width = max(0, max_width - suffix_width)

    out = _clip_fragment_line(line, max_width=body_width)
    out.append((suffix_style, suffix))

    return out


def _clip_plain_line(
    text: str,
    *,
    style: str,
    max_width: int
) -> list[tuple[str, str]]:
    """把纯文本裁剪成单个显示行。"""
    return _clip_fragment_line([(style, text)], max_width=max_width)


def _clip_fragment_line(
    line: list[tuple[str, str]],
    *,
    max_width: int
) -> list[tuple[str, str]]:
    """按显示宽度裁剪格式化单行。"""
    remaining_width = max(0, int(max_width))

    out: list[tuple[str, str]] = []

    for style, text in line:
        if remaining_width <= 0:
            break
        chunk, _rest = _take_display_width(text, remaining_width)
        if chunk:
            out.append((style, chunk))
            remaining_width -= max(0, get_cwidth(chunk))

    return out


def _take_display_width(text: str, max_width: int) -> tuple[str, str]:
    """从文本开头取出不超过指定显示宽度的部分。"""
    limit = max(0, int(max_width))
    used = 0
    end = 0

    for index, char in enumerate(str(text)):
        char_width = max(0, get_cwidth(char))
        if used + char_width > limit:
            break
        used += char_width
        end = index + 1
    value = str(text)
    return value[:end], value[end:]


def _trim_trailing_space(
    line: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """移除自动换行产生的行尾空白。"""
    out = list(line)
    while out and not out[-1][1].rstrip():
        out.pop()
    if out:
        style, text = out[-1]
        trimmed = text.rstrip()
        if trimmed:
            out[-1] = style, trimmed
        else:
            out.pop()
    return out


def _decision_parts(
    decision: str,
    *,
    approval: ApprovalPresentation,
    label_style: str,
    shortcut_style: str,
    keymap: TuiApprovalKeymap,
) -> list[tuple[str, str]]:
    """生成审批选项标签和快捷键片段。"""
    amendment = (
        approval.amendment
        if isinstance(approval, ExecApprovalPresentation)
        else None
    )

    label = approval_decision_label(
        decision,
        amendment=amendment,
        kind=approval.context.kind,
    )
    shortcut = approval_decision_shortcut_label(
        keymap,
        decision,
        kind=approval.context.kind,
    )
    parts = [(label_style, label)]

    if shortcut:
        parts.extend([
            (label_style, " ("),
            (shortcut_style, shortcut),
            (label_style, ")"),
        ])
    return parts


if __name__ == '__main__':
    pass
