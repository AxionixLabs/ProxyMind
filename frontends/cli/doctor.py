# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import os
import shutil
import sys
import typing
from dataclasses import dataclass
from pathlib import Path

from agent.ports.presentation import (
    StyledBlock,
    TextSpan,
    TextStyle,
    ApplicationView,
)
from frontends.terminal.semantic_styles import (
    TerminalSemanticRole,
    semantic_text_style,
)
from infrastructure.config.paths import (
    ApplicationMode,
    resolve_application_layout,
)
from infrastructure.config.runtime_paths import (
    application_config_path,
    runtimes_dir,
    state_home,
)
from infrastructure.config.schema import ConfigOverride
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore
from infrastructure.errors import AppError
from infrastructure.mcp.settings import normalize_mcp_servers
from infrastructure.platform.macos_security import macos_path_has_quarantine
from infrastructure.platform.shell_tools import (
    SHELL_TOOL_LAYOUT,
    executable_name,
)
from infrastructure.services.runtime_context import ServiceRuntimeSpec
from infrastructure.services.runtime_setup import resolve_service_runtime
from metadata import const
from .commands import DoctorCommand
from .frontend import resolve_cli_frontend
from .selection import resolve_cli_output_mode

DoctorStatus = typing.Literal["pass", "warn", "fail"]
MINIMUM_PYTHON = (3, 11)
DOCTOR_TOOLS = tuple(SHELL_TOOL_LAYOUT)


@dataclass(frozen=True, slots=True)
class DoctorContext(object):
    """保存本地诊断所需的只读路径和运行形态。"""
    platform: str
    entry_mode: ApplicationMode
    entry_root: Path
    state_home: Path
    config_path: Path
    supports: Path
    packaged: bool
    runtime_spec: ServiceRuntimeSpec | None
    config_overrides: tuple[ConfigOverride, ...] = ()
    config_profile: str | None = None


@dataclass(frozen=True, slots=True)
class DoctorCheck(object):
    """描述一项本地环境检查结果。"""
    key: str
    name: str
    status: DoctorStatus
    summary: str
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        """返回不包含敏感配置值的序列化结果。"""
        result = {
            "key": self.key,
            "name": self.name,
            "status": self.status,
            "summary": self.summary,
        }
        if self.detail:
            result["detail"] = self.detail
        return result


@dataclass(frozen=True, slots=True)
class DoctorReport(object):
    """汇总本地环境诊断结果。"""
    checks: tuple[DoctorCheck, ...]
    version: str = const.APP_VERSION

    @property
    def ok(self) -> bool:
        """返回诊断是否没有失败项。"""
        return all(check.status != "fail" for check in self.checks)

    @property
    def exit_code(self) -> int:
        """返回适合命令行进程使用的退出码。"""
        return 0 if self.ok else 1

    def count(self, status: DoctorStatus) -> int:
        """统计指定状态的检查项数量。"""
        return sum(check.status == status for check in self.checks)

    def to_dict(self) -> dict[str, object]:
        """返回结构化诊断报告。"""
        return {
            "type": "doctor.report",
            "version": self.version,
            "ok": self.ok,
            "exit_code": self.exit_code,
            "summary": {
                "passed": self.count("pass"),
                "warnings": self.count("warn"),
                "failed": self.count("fail"),
            },
            "checks": [check.to_dict() for check in self.checks],
        }


def _platform_check(context: DoctorContext) -> DoctorCheck:
    """检查当前平台是否属于正式支持范围。"""
    if context.platform in {"win32", "darwin"}:
        return DoctorCheck(
            "platform",
            "Platform",
            "pass",
            f"{context.platform} is supported",
        )
    return DoctorCheck(
        "platform",
        "Platform",
        "fail",
        f"{context.platform} is not supported",
        f"{const.APP_DESC} currently supports Windows and macOS.",
    )


def _python_check() -> DoctorCheck:
    """检查 Python 解释器版本。"""
    current = sys.version_info[:3]
    version = ".".join(str(part) for part in current)

    if current >= MINIMUM_PYTHON:
        return DoctorCheck("python", "Python", "pass", version)

    minimum = ".".join(str(part) for part in MINIMUM_PYTHON)

    return DoctorCheck(
        "python",
        "Python",
        "fail",
        version,
        f"Python {minimum} or newer is required.",
    )


def _entry_layout_check(context: DoctorContext) -> DoctorCheck:
    """检查入口根目录和平台资源目录是否符合统一布局。"""
    if not context.entry_root.is_dir():
        return DoctorCheck(
            "entry_layout",
            "Entry layout",
            "fail",
            f"{context.entry_mode} root is unavailable",
            str(context.entry_root),
        )
    if not context.supports.is_dir():
        status: DoctorStatus = "fail" if context.packaged else "warn"
        return DoctorCheck(
            "entry_layout",
            "Entry layout",
            status,
            f"{context.entry_mode} supports directory is unavailable",
            str(context.supports),
        )

    return DoctorCheck(
        "entry_layout",
        "Entry layout",
        "pass",
        context.entry_mode,
        f"root={context.entry_root}; supports={context.supports}",
    )


def _state_home_check(context: DoctorContext) -> DoctorCheck:
    """只读检查运行状态根是否存在且可读写。"""
    home = context.state_home
    label = f"{const.APP_DESC} state home"

    if not home.exists():
        return DoctorCheck(
            "state_home",
            label,
            "warn",
            "not created yet",
            str(home),
        )

    if not home.is_dir():
        return DoctorCheck(
            "state_home",
            label,
            "fail",
            "path is not a directory",
            str(home),
        )

    if not os.access(home, os.R_OK | os.W_OK):
        return DoctorCheck(
            "state_home",
            label,
            "fail",
            "directory is not readable and writable",
            str(home),
        )

    return DoctorCheck("state_home", label, "pass", str(home))


def _config_check(context: DoctorContext) -> DoctorCheck:
    """检查主配置文件是否可解析及主模型是否启用。"""
    target = context.config_path
    if not target.exists():
        return DoctorCheck(
            "config",
            "Config",
            "warn",
            "config.toml is not created yet",
            str(target),
        )
    if not target.is_file():
        return DoctorCheck(
            "config",
            "Config",
            "fail",
            "config.toml is not a file",
            str(target),
        )

    try:
        resolution = ConfigSession(
            ConfigStore(target),
            context.config_overrides,
            profile=context.config_profile,
            workspace=Path.cwd(),
        ).resolve(create=False)
    except (TypeError, ValueError) as error:
        return DoctorCheck(
            "config",
            "Config",
            "fail",
            "config.toml cannot be loaded",
            f"{type(error).__name__}: {error}",
        )

    config = resolution.config

    layer_summary = " > ".join(
        layer.scope if layer.enabled else f"{layer.scope}(disabled)"
        for layer in resolution.layers
    )

    detail = f"{target}; layers={layer_summary}"

    if resolution.project_trust is not None:
        project_trust = resolution.project_trust
        detail += f"; project={project_trust.project_root}"
        if project_trust.trust_root != project_trust.project_root:
            detail += f"; trust={project_trust.trust_root}"
        detail += f"; trust_level={project_trust.level or 'unknown'}"

    if resolution.startup_warnings:
        detail += f"; config_warnings={len(resolution.startup_warnings)}"

    disabled_layers = sum(not layer.enabled for layer in resolution.layers)
    if disabled_layers:
        detail += f"; disabled_layers={disabled_layers}"

    model_value = config.get("model", {})

    model: dict[str, object] = (
        model_value if isinstance(model_value, dict) else {}
    )

    primary_value = model.get("primary", {})

    primary: dict[str, object] = (
        primary_value if isinstance(primary_value, dict) else {}
    )

    provider = str(primary.get("provider") or "").strip()
    model_name = str(primary.get("model") or "").strip()
    enabled = bool(primary.get("enabled"))

    missing = [field for field in ("model", "base_url") if not str(primary.get(field) or "").strip()]
    model_ready = enabled and bool(provider) and not missing
    if model_ready and not resolution.startup_warnings:
        return DoctorCheck(
            "config",
            "Config",
            "pass",
            f"primary model enabled ({provider}/{model_name})",
            detail,
        )
    issues: list[str] = []
    if not provider:
        issues.append("model_provider is not set")
    elif missing:
        issues.append(f"[model_providers.{provider}] missing {', '.join(missing)}")
    elif not model_ready:
        issues.append("primary model is disabled or incomplete")
    if resolution.startup_warnings:
        issues.append("project config contains ignored user-level settings")
    return DoctorCheck(
        "config",
        "Config",
        "warn",
        "; ".join(issues),
        detail,
    )


def _mcp_config_check(context: DoctorContext) -> DoctorCheck:
    """检查有效配置中的外部 MCP 服务。"""
    target = context.config_path
    if not target.exists():
        return DoctorCheck(
            "external_mcp",
            "External MCP",
            "warn",
            "config.toml is not created yet",
            str(target),
        )

    try:
        resolution = ConfigSession(
            ConfigStore(target),
            context.config_overrides,
            profile=context.config_profile,
            workspace=Path.cwd(),
        ).resolve(create=False)
        servers = normalize_mcp_servers(
            resolution.config.get("mcp_servers")
        )
    except (OSError, TypeError, ValueError) as error:
        return DoctorCheck(
            "external_mcp",
            "External MCP",
            "fail",
            "MCP configuration is invalid",
            str(error),
        )

    enabled = sum(server.get("enabled", True) is not False for server in servers)
    layers = " > ".join(
        layer.scope if layer.enabled else f"{layer.scope}(disabled)"
        for layer in resolution.layers
    )

    return DoctorCheck(
        "external_mcp",
        "External MCP",
        "pass",
        f"{len(servers)} configured, {enabled} enabled",
        f"{target}; layers={layers}",
    )


def _tool_service_check(context: DoctorContext) -> DoctorCheck:
    """检查当前运行形态下的工具服务组件。"""
    spec = context.runtime_spec
    if spec is None:
        return DoctorCheck(
            "tool_service",
            "Local tool runtime",
            "warn",
            "runtime cannot be resolved on this platform",
        )
    if not context.packaged:
        return DoctorCheck(
            "tool_service",
            "Local tool runtime",
            "pass",
            "development Python module",
            " ".join(spec.launch_command),
        )

    executable = spec.executable
    if executable is not None and Path(executable).is_file():
        return DoctorCheck(
            "tool_service",
            "Local tool runtime",
            "pass",
            str(executable),
        )
    return DoctorCheck(
        "tool_service",
        "Local tool runtime",
        "warn",
        "runtime asset is not installed",
        str(spec.installer.root),
    )


def _tool_check(context: DoctorContext, tool: str) -> DoctorCheck:
    """检查一个内置 coding 工具的 bundled 或系统命令。"""
    folder_name, command_name = SHELL_TOOL_LAYOUT[tool]

    bundled = context.supports / folder_name / executable_name(command_name)
    if bundled.is_file():
        if not os.access(bundled, os.X_OK):
            return DoctorCheck(
                f"tool.{tool}",
                tool,
                "fail",
                "bundled executable is not executable",
                str(bundled),
            )
        if context.platform == "darwin":
            try:
                quarantined = macos_path_has_quarantine(bundled)
            except OSError as error:
                return DoctorCheck(
                    f"tool.{tool}",
                    tool,
                    "warn",
                    "unable to inspect macOS quarantine",
                    f"{bundled}: {error}",
                )
            if quarantined:
                return DoctorCheck(
                    f"tool.{tool}",
                    tool,
                    "fail",
                    "bundled executable is quarantined",
                    str(bundled),
                )
        return DoctorCheck(
            f"tool.{tool}",
            tool,
            "pass",
            "bundled",
            str(bundled),
        )

    system_command = shutil.which(command_name)
    if system_command:
        return DoctorCheck(
            f"tool.{tool}",
            tool,
            "pass",
            "system",
            system_command,
        )
    return DoctorCheck(
        f"tool.{tool}",
        tool,
        "warn",
        "not found",
        str(bundled),
    )


def diagnose(context: DoctorContext) -> DoctorReport:
    """执行不会创建文件、启动进程或访问网络的本地诊断。"""
    checks = [
        _platform_check(context),
        _python_check(),
        _entry_layout_check(context),
        _state_home_check(context),
        _config_check(context),
        _mcp_config_check(context),
        _tool_service_check(context),
    ]
    checks.extend(_tool_check(context, tool) for tool in DOCTOR_TOOLS)
    return DoctorReport(checks=tuple(checks))


def render_doctor_report(report: DoctorReport) -> StyledBlock:
    """把诊断报告转换为跨终端文本展示模型。"""
    label_styles: dict[DoctorStatus, TextStyle] = {
        "pass": semantic_text_style(TerminalSemanticRole.SUCCESS, bold=True),
        "warn": semantic_text_style(TerminalSemanticRole.ATTENTION, bold=True),
        "fail": semantic_text_style(TerminalSemanticRole.FAILURE, bold=True),
    }

    title = f"{const.APP_DESC} doctor {report.version}\n"

    plain_parts = [title]

    spans: list[TextSpan] = [
        TextSpan(
            title,
            semantic_text_style(TerminalSemanticRole.ACCENT, bold=True),
        )
    ]

    for check in report.checks:
        label = f"[{check.status.upper():4}]"
        line = f"{label} {check.name}: {check.summary}\n"
        plain_parts.append(line)
        spans.extend((
            TextSpan(label, label_styles[check.status]),
            TextSpan(f" {check.name}: {check.summary}\n"),
        ))

        if check.detail:
            detail = f"       {check.detail}\n"
            plain_parts.append(detail)
            spans.append(TextSpan(detail, TextStyle(dim=True)))

    summary = (
        f"Summary: {report.count('pass')} passed, "
        f"{report.count('warn')} warnings, "
        f"{report.count('fail')} failed"
    )
    plain_parts.append(summary)

    spans.append(TextSpan(summary, TextStyle(bold=True)))

    return StyledBlock(
        plain_text="".join(plain_parts),
        spans=tuple(spans),
    )


def run_doctor_command(
    command: DoctorCommand,
    *,
    entry_file: str | None,
    config_overrides: tuple[ConfigOverride, ...] = (),
    config_profile: str | None = None
) -> int:
    """解析只读诊断上下文并输出检查结果。"""
    output_mode = resolve_cli_output_mode(command)
    frontend = resolve_cli_frontend(output_mode)

    try:
        layout = resolve_application_layout(entry_file=entry_file)
    except ValueError as error:
        raise AppError(f"Application entry is unsupported: {error}") from error

    runtime_spec = None

    if layout.platform in {"win32", "darwin"}:
        runtime_spec = resolve_service_runtime(
            platform=layout.platform,
            cache_root=runtimes_dir(),
            level=const.SHOW_LEVEL,
            packaged=layout.packaged,
            application_root=str(layout.root),
        )

    report = diagnose(DoctorContext(
        platform=layout.platform,
        entry_mode=layout.mode,
        entry_root=layout.root,
        state_home=state_home(),
        config_path=application_config_path(),
        supports=layout.supports,
        packaged=layout.packaged,
        runtime_spec=runtime_spec,
        config_overrides=config_overrides,
        config_profile=config_profile,
    ))
    frontend.application.emit(ApplicationView(
        type="json" if command.output_format == "json" else "doctor",
        renderable=(
            report.to_dict()
            if command.output_format == "json"
            else render_doctor_report(report)
        ),
    ))
    return report.exit_code


if __name__ == '__main__':
    pass
