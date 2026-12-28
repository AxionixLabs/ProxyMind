# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import dataclass

from agent.domain.tool_policy import ToolFilterMode
from infrastructure.config.schema import ConfigOverride

OutputFormat = typing.Literal[
    "text",
    "json"
]

SessionArchiveAction = typing.Literal[
    "archive",
    "unarchive"
]

CompletionShell = typing.Literal[
    "bash",
    "elvish",
    "fish",
    "powershell",
    "zsh",
]

McpApprovalModeValue = typing.Literal[
    "auto",
    "prompt",
    "writes",
    "approve",
]

COMPLETION_SHELLS: tuple[CompletionShell, ...] = (
    "bash",
    "elvish",
    "fish",
    "powershell",
    "zsh",
)

TOOL_SERVICE_PROFILES: tuple[ToolFilterMode, ...] = ("app", "api")


@dataclass(frozen=True, slots=True)
class InteractiveCommand(object):
    """描述默认交互式入口。"""
    prompt: str | None = None
    images: tuple[str, ...] = ()
    model: str | None = None
    tool_service_profile: ToolFilterMode | None = None


@dataclass(frozen=True, slots=True)
class ResumeCommand(object):
    """描述交互式会话恢复入口。"""
    session_id: str | None = None
    prompt: str | None = None
    images: tuple[str, ...] = ()
    model: str | None = None
    last: bool = False
    all_workspaces: bool = False
    include_non_interactive: bool = False
    tool_service_profile: ToolFilterMode | None = None


@dataclass(frozen=True, slots=True)
class SessionArchiveCommand(object):
    """描述本地会话归档或恢复命令。"""
    action: SessionArchiveAction
    target: str


@dataclass(frozen=True, slots=True)
class ExecCommand(object):
    """描述单次无头执行入口。"""
    prompt: str
    images: tuple[str, ...] = ()
    model: str | None = None
    output_format: OutputFormat = "text"
    tool_service_profile: ToolFilterMode | None = None
    bypass_hook_trust: bool = False


@dataclass(frozen=True, slots=True)
class AgentListenCommand(object):
    """描述远端任务订阅入口。"""
    tool_service_profile: ToolFilterMode | None = None


@dataclass(frozen=True, slots=True)
class RuntimeUpgradeCommand(object):
    """描述运行组件升级入口。"""


@dataclass(frozen=True, slots=True)
class DoctorCommand(object):
    """描述本地环境诊断入口。"""
    output_format: OutputFormat = "text"


@dataclass(frozen=True, slots=True)
class McpServerCommand(object):
    """描述 stdio MCP 服务入口。"""


@dataclass(frozen=True, slots=True)
class CompletionCommand(object):
    """描述 shell 补全脚本生成入口。"""
    shell: CompletionShell = "bash"


@dataclass(frozen=True, slots=True)
class McpListCommand(object):
    """描述外部 MCP 服务列表命令。"""
    output_format: OutputFormat = "text"


@dataclass(frozen=True, slots=True)
class McpGetCommand(object):
    """描述外部 MCP 服务查询命令。"""
    name: str
    output_format: OutputFormat = "text"


@dataclass(frozen=True, slots=True)
class McpLoginCommand:
    """描述一次显式 MCP 授权及回调输入选择，None 范围继承配置或发现结果。"""

    name: str
    scopes: tuple[str, ...] | None = None
    timeout_sec: float | None = None
    manual: bool = False


@dataclass(frozen=True, slots=True)
class McpLogoutCommand:
    """描述清除指定原始配置键的本地 OAuth 凭据。"""

    name: str


@dataclass(frozen=True, slots=True)
class McpAddCommand(object):
    """描述外部 MCP 服务添加命令。"""
    name: str
    url: str | None = None
    bearer_token_env_var: str | None = None
    stdio_command: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    headers: tuple[tuple[str, str], ...] = ()
    env_http_headers: tuple[tuple[str, str], ...] = ()
    cwd: str | None = None
    enabled: bool = True
    required: bool = False
    enabled_tools: tuple[str, ...] | None = None
    disabled_tools: tuple[str, ...] | None = None
    approval_mode: McpApprovalModeValue | None = None
    startup_timeout_sec: float | None = None
    tool_timeout_sec: float | None = None


@dataclass(frozen=True, slots=True)
class McpRemoveCommand(object):
    """描述外部 MCP 服务删除命令。"""
    name: str


@dataclass(frozen=True, slots=True)
class McpSetEnabledCommand(object):
    """描述外部 MCP 服务启用状态命令。"""
    name: str
    enabled: bool


RuntimeCommand: typing.TypeAlias = (
    InteractiveCommand
    | ResumeCommand
    | ExecCommand
    | AgentListenCommand
)

ApplicationCommand: typing.TypeAlias = RuntimeCommand | RuntimeUpgradeCommand

McpRegistryCommand: typing.TypeAlias = (
    McpListCommand
    | McpGetCommand
    | McpAddCommand
    | McpRemoveCommand
    | McpSetEnabledCommand
    | McpLoginCommand
    | McpLogoutCommand
)

CliCommand: typing.TypeAlias = (
    ApplicationCommand
    | SessionArchiveCommand
    | DoctorCommand
    | McpRegistryCommand
)

ParsedCommand: typing.TypeAlias = (
    CliCommand
    | McpServerCommand
    | CompletionCommand
)


@dataclass(frozen=True, slots=True)
class CliInvocation(object):
    """描述一次命令及其进程级配置覆盖。"""
    command: ParsedCommand
    config_overrides: tuple[ConfigOverride, ...] = ()
    profile: str | None = None
    working_directory: str | None = None


def command_uses_tool_service(command: RuntimeCommand) -> bool:
    """返回命令是否要求启动并接入工具服务。"""
    return command.tool_service_profile is not None


def command_tool_service_profile(command: RuntimeCommand) -> ToolFilterMode | None:
    """返回命令请求使用的本地工具过滤配置。"""
    return command.tool_service_profile


if __name__ == '__main__':
    pass
