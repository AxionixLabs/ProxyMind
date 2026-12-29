# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import re
import typing
from dataclasses import dataclass

from metadata import const

HookEventName = typing.Literal[
    "PreModelRequest",
    "PostModelRequest",
    "PreToolUse",
    "PermissionRequest",
    "PostToolUse",
    "PreCompact",
    "PostCompact",
    "SessionStart",
    "SessionEnd",
    "UserPromptSubmit",
    "SubagentStart",
    "SubagentStop",
    "Stop",
    "Interrupt",
]

HookMatcherSubject = typing.Literal[
    "tool_name",
    "compact_trigger",
    "session_reason",
    "agent_type",
]

HookTrustPolicy = typing.Literal[
    "managed",
    "content_hash",
]

HookStateTable = dict[str, dict[str, bool | str]]

DEFAULT_ADDITIONAL_CONTEXT_TOKEN_LIMIT = 2500

SessionEndReason = typing.Literal[
    "exit",
    "archive",
    "reset",
    "switch",
    "idle",
    "deleted",
    "error",
]

CompactTriggerReason = typing.Literal[
    "manual",
    "auto",
    "overflow",
]

CompactTriggerSource = typing.Literal[
    "client",
    "server"
]

CompactResultSource = typing.Literal["server", "fallback"]

CompactOutcome = typing.Literal[
    "completed",
    "failed",
    "interrupted",
]

HOOK_STATE_FIELDS = frozenset({
    "enabled",
    "trusted_hash",
})

HOOK_HASH_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")


class HookConfigError(ValueError):
    """表示 Hook 配置不符合约束。"""


@dataclass(frozen=True, slots=True)
class HookEventConfigSpec:
    """定义生命周期事件的配置约束。"""
    description: str
    matcher_subject: HookMatcherSubject | None
    supports_additional_context: bool


HOOK_EVENT_CONFIG_SPECS: dict[HookEventName, HookEventConfigSpec] = {
    "PreModelRequest": HookEventConfigSpec(
        description="Before a model request",
        matcher_subject=None,
        supports_additional_context=False,
    ),
    "PostModelRequest": HookEventConfigSpec(
        description="After a model request",
        matcher_subject=None,
        supports_additional_context=False,
    ),
    "PreToolUse": HookEventConfigSpec(
        description="Before a tool executes",
        matcher_subject="tool_name",
        supports_additional_context=True,
    ),
    "PermissionRequest": HookEventConfigSpec(
        description="When permission is requested",
        matcher_subject="tool_name",
        supports_additional_context=False,
    ),
    "PostToolUse": HookEventConfigSpec(
        description="After a tool executes",
        matcher_subject="tool_name",
        supports_additional_context=True,
    ),
    "PreCompact": HookEventConfigSpec(
        description="Before context compaction",
        matcher_subject="compact_trigger",
        supports_additional_context=False,
    ),
    "PostCompact": HookEventConfigSpec(
        description="After context compaction",
        matcher_subject="compact_trigger",
        supports_additional_context=False,
    ),
    "SessionStart": HookEventConfigSpec(
        description="When a new session starts",
        matcher_subject="session_reason",
        supports_additional_context=True,
    ),
    "SessionEnd": HookEventConfigSpec(
        description="Right before a session ends",
        matcher_subject="session_reason",
        supports_additional_context=False,
    ),
    "UserPromptSubmit": HookEventConfigSpec(
        description="When the user submits a prompt",
        matcher_subject=None,
        supports_additional_context=True,
    ),
    "SubagentStart": HookEventConfigSpec(
        description="When a subagent starts",
        matcher_subject="agent_type",
        supports_additional_context=True,
    ),
    "SubagentStop": HookEventConfigSpec(
        description="Before a subagent stops",
        matcher_subject="agent_type",
        supports_additional_context=False,
    ),
    "Stop": HookEventConfigSpec(
        description=f"Right before {const.APP_DESC} ends its turn",
        matcher_subject=None,
        supports_additional_context=False,
    ),
    "Interrupt": HookEventConfigSpec(
        description="When an active root turn is interrupted",
        matcher_subject=None,
        supports_additional_context=False,
    ),
}

HOOK_EVENT_NAMES: tuple[HookEventName, ...] = tuple(HOOK_EVENT_CONFIG_SPECS)


@dataclass(frozen=True, slots=True)
class CommandHookHandlerConfig:
    """描述一个可执行的本地命令 Hook。"""

    type: typing.Literal["command"]
    command: str
    command_windows: str | None
    status_message: str | None
    timeout_sec: int
    run_async: bool
    additional_context_limit: int | None

    def command_for_platform(self, platform: str) -> str:
        """返回当前平台应执行的命令。"""
        if platform == "nt" and self.command_windows:
            return self.command_windows
        return self.command


@dataclass(frozen=True, slots=True)
class McpToolHookHandlerConfig:
    """描述一个指向已注册 MCP 工具的 Hook。"""

    type: typing.Literal["mcp_tool"]
    server: str
    tool: str
    input: dict[str, typing.Any]
    status_message: str | None
    timeout_sec: int
    additional_context_limit: int | None

    @property
    def run_async(self) -> bool:
        """返回 MCP Hook 是否异步执行。"""
        return False


HookHandlerConfig: typing.TypeAlias = (
    CommandHookHandlerConfig | McpToolHookHandlerConfig
)

@dataclass(frozen=True, slots=True)
class HookDefinitionConfig:
    """描述已经解析并带有来源信息的 Hook。"""
    key: str
    event: HookEventName
    handler: HookHandlerConfig
    matcher: str
    source_scope: str
    source_path: str | None
    trust_policy: HookTrustPolicy
    content_hash: str


def normalize_hook_state_table(raw: typing.Any) -> HookStateTable:
    """校验并规范化用户配置中的 Hook 状态表。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise HookConfigError("hooks.state must be a table")

    normalized: HookStateTable = {}
    for raw_key, raw_state in raw.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise HookConfigError("hooks.state key must be a non-empty string")
        key = raw_key.strip()
        if not isinstance(raw_state, dict):
            raise HookConfigError(f"hooks.state.{key} must be a table")

        unknown = sorted(set(raw_state).difference(HOOK_STATE_FIELDS))
        if unknown:
            raise HookConfigError(
                f"unknown hook state key: hooks.state.{key}.{unknown[0]}"
            )

        state: dict[str, bool | str] = {}
        if "enabled" in raw_state:
            enabled = raw_state["enabled"]
            if not isinstance(enabled, bool):
                raise HookConfigError(
                    f"hooks.state.{key}.enabled must be a boolean"
                )
            state["enabled"] = enabled

        if "trusted_hash" in raw_state:
            trusted_hash = raw_state["trusted_hash"]
            if (
                not isinstance(trusted_hash, str)
                or not HOOK_HASH_PATTERN.fullmatch(trusted_hash)
            ):
                raise HookConfigError(
                    f"hooks.state.{key}.trusted_hash must be a sha256 hash"
                )
            state["trusted_hash"] = trusted_hash

        normalized[key] = state

    return normalized


if __name__ == '__main__':
    pass
