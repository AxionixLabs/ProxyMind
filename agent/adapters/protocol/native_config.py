# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import json
import os
import shutil
import sys
import tomllib
import typing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from agent.application.config.settings import (
    AgentSettings,
    FeatureSettings,
)
from metadata import const
from protocol.schema.model_config import parse_model_context_config

if typing.TYPE_CHECKING:
    from agent_runtime import (
        AgentRuntimeConfig,
        AsyncAgentRuntimeClient,
        ReceiptStore,
    )
    from agent.protocol.json_value import ThawedJsonValue


@dataclass(frozen=True, slots=True)
class NativeRuntime:
    """定位本地内核和独立的持久化目录，不使用服务端执行地址。"""

    binary: Path
    home: Path
    active_preferences: typing.Callable[[], typing.Mapping[str, ThawedJsonValue]] | None = None
    bundled_skills: Path | None = None
    skill_settings: typing.Callable[[], ThawedJsonValue] | None = None

    @classmethod
    def discover(
        cls, root: Path, state: Path, *,
        active_preferences: typing.Callable[[], typing.Mapping[str, ThawedJsonValue]] | None = None,
        skill_settings: typing.Callable[[], ThawedJsonValue] | None = None,
    ) -> NativeRuntime:
        """优先使用显式路径，其次使用安装包内核和开发环境程序。"""
        platform = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")
        name = "eidos-server.exe" if sys.platform == "win32" else "eidos-server"
        bundled = root / const.SCHEMATIC / const.KERNEL / platform / name
        configured = os.environ.get("EIDOS_SERVER_BIN")
        if configured and not Path(configured).is_absolute():
            raise ValueError("EIDOS_SERVER_BIN 必须是绝对路径")
        binary = Path(configured) if configured else bundled
        if not configured and not bundled.is_file():
            binary = Path(shutil.which(name) or bundled)
        home = Path(os.environ.get("EIDOS_HOME") or state / "kernel").expanduser().resolve()
        return cls(binary, home, active_preferences, root / const.SCHEMATIC / "skills" / "bundled", skill_settings)

    async def skills_config(self, client: AsyncAgentRuntimeClient, cwd: str) -> dict[str, ThawedJsonValue]:
        """注册产品内置目录，按内核实际发现的技能应用用户选择，正文及索引由内核加载。"""
        from agent_runtime.generated.v2_all import (
            SkillsExtraRootsSetResponse,
            SkillsListResponse,
        )

        if self.bundled_skills and self.bundled_skills.is_dir():
            await client.request(
                "skills/extraRoots/set", {"extraRoots": [str(self.bundled_skills.resolve())]},
                response_model=SkillsExtraRootsSetResponse,
            )
        settings = self.skill_settings() if self.skill_settings else None
        if not isinstance(settings, dict):
            return {}

        def names(key: str) -> set[str]:
            """采用与选择界面相同的名称匹配方式。"""
            values = settings.get(key)
            if not isinstance(values, list):
                return set()
            return {item.strip().lower() for item in values if isinstance(item, str) and item.strip()}

        enabled, disabled = names("enabled"), names("disabled")
        if not enabled and not disabled:
            return {}
        catalog = await client.request("skills/list", {"cwds": [cwd]}, response_model=SkillsListResponse)
        if len(catalog.data) != 1:
            raise ValueError("无法核对当前工作区的技能目录")
        rules: list[ThawedJsonValue] = []
        for skill in catalog.data[0].skills:
            name = skill.name.strip().lower()
            if name in disabled or (enabled and name not in enabled):
                rules.append({"path": skill.path.root, "enabled": False})
        return {"skills.config": rules} if rules else {}

    def _windows_sandbox_configured(self) -> bool:
        """保留内核状态目录里显式配置的 Windows 沙箱后端。"""
        path = self.home / "config.toml"
        if not path.is_file():
            return False
        with path.open("rb") as stream:
            windows = tomllib.load(stream).get("windows")
        return isinstance(windows, dict) and "sandbox" in windows

    def configure(
        self,
        cwd: str,
        preferences: typing.Mapping[str, ThawedJsonValue],
        receipts: ReceiptStore,
        *,
        operation: typing.Literal["turn", "compact", "fork", "management"] = "turn",
        features: FeatureSettings = FeatureSettings(),
        agents: AgentSettings = AgentSettings(),
    ) -> AgentRuntimeConfig:
        """按轮冻结模型配置，模型密钥仅通过子进程环境传递。"""
        from agent_runtime import AgentRuntimeConfig

        if not self.binary.is_file():
            raise FileNotFoundError(f"缺少本地执行内核 {self.binary}，请设置 EIDOS_SERVER_BIN")
        env = {
            key: value for key, value in os.environ.items()
            if key.upper() in {
                "HOME", "USER", "PATH", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL",
                "SHELL", "USERPROFILE", "SYSTEMROOT", "LOCALAPPDATA", "APPDATA",
                "COMSPEC", "PATHEXT", "AGENT_CA_CERTIFICATE",
            }
        }
        interactive = operation == "turn"
        overrides = [
            "analytics.enabled=false", "check_for_update_on_startup=false", "feedback.enabled=false",
            "tools.update_plan.enabled=true",
            "skills.bundled.enabled=false",
            f"agents.enabled={str(interactive and features.subagents).lower()}",
            f"features.multi_agent_v2.enabled={str(interactive and features.subagents).lower()}",
            f"agents.max_concurrent_threads_per_session={agents.max_concurrent_threads_per_session}",
            f"agents.max_depth={agents.max_depth}",
            f"features.request_permissions_tool={str(interactive and features.request_permissions_tool).lower()}",
            f"features.exec_permission_approvals={str(interactive and features.exec_permission_approvals).lower()}",
        ]
        # Windows 的读写策略与执行后端独立。缺少后端时，即使只读命令也会被拒绝。
        if sys.platform == "win32" and not self._windows_sandbox_configured():
            overrides.append('windows.sandbox="unelevated"')
        selected = preferences.get("primary")
        primary = selected if isinstance(selected, dict) else {}
        provider = str(primary.get("provider") or "").strip()
        section = f"[model_providers.{provider}]" if provider else "model_provider"
        model = str(primary.get("model") or "").strip()
        endpoint = str(primary.get("base_url") or "").strip()
        needs_model = operation != "management"
        if needs_model and (endpoint or primary.get("apikey")) and not model:
            raise ValueError(f"请在客户端 config.toml 的 {section} 中填写 model")
        if needs_model and primary.get("enabled"):
            if model:
                overrides.append("model=" + json.dumps(model, ensure_ascii=False))
            if endpoint:
                url = urlsplit(endpoint)
                if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None or url.query or url.fragment:
                    raise ValueError("请配置不含凭据的模型服务根地址")
                route = primary.get("route") or "responses"
                wire = {"responses": "responses", "chat_completions": "chat", "messages": "anthropic"}.get(str(route))
                if not wire:
                    raise ValueError(f"本地内核不支持此模型协议 {route}")
                prefix = "model_providers.host."
                overrides.extend((
                    'model_provider="host"',
                    prefix + 'name="Host"',
                    prefix + "base_url=" + json.dumps(endpoint.rstrip("/")),
                    prefix + "wire_api=" + json.dumps(wire),
                    prefix + "requires_openai_auth=false",
                ))
                limits = parse_model_context_config(primary)
                capabilities: list[str] = []
                if wire in {"chat", "anthropic"}:
                    capabilities.append("apply_patch = true")
                    if interactive and features.subagents:
                        overrides.append("features.multi_agent_v2.use_tool_namespace=false")
                if "model_context_window" in limits:
                    capabilities.append(f"context_window = {limits['model_context_window']}")
                if capabilities:
                    slug = json.dumps(model, ensure_ascii=False)
                    overrides.append(prefix + f"models={{ {slug} = {{ {', '.join(capabilities)} }} }}")
                if "model_auto_compact_token_limit" in limits:
                    overrides.append(f"model_auto_compact_token_limit={limits['model_auto_compact_token_limit']}")
                key = primary.get("apikey")
                if not key and provider and self.active_preferences is not None:
                    current = self.active_preferences().get("primary")
                    if isinstance(current, dict) and current.get("enabled") and all(
                        current.get(field) == primary.get(field)
                        for field in ("provider", "kind", "route", "base_url")
                    ):
                        key = current.get("apikey")
                if isinstance(key, str) and key:
                    env["AGENT_MODEL_KEY"] = key
                    overrides.append(prefix + 'env_key="AGENT_MODEL_KEY"')
            elif primary.get("apikey"):
                raise ValueError(f"请在客户端 config.toml 的 {section} 中填写密钥对应的模型服务地址 base_url")
            effort = primary.get("reasoning_effort")
            if effort in ("minimal", "low", "medium", "high", "xhigh"):
                overrides.append("model_reasoning_effort=" + json.dumps(effort))
        if needs_model and not any(item.startswith("model_provider=") for item in overrides):
            if not (self.home / "config.toml").is_file():
                fields = "base_url" if model else "model 和 base_url"
                raise ValueError(f"请在客户端 config.toml 的 {section} 中填写 {fields}，运行 doctor 可查看配置路径")
            if key := os.environ.get("AGENT_MODEL_KEY"):
                env["AGENT_MODEL_KEY"] = key
        return AgentRuntimeConfig(
            server_bin=str(self.binary), home=str(self.home), cwd=cwd,
            config_overrides=tuple(overrides), env=env, expected_version="0.1.0",
            required_capabilities=("approvals", "userInput", "thread/tools/replace") if operation == "turn" else (),
            tool_capabilities={"dynamicTools": True, "userInput": True, "approvals": True} if operation == "turn" else None,
            receipts=receipts,
        )


if __name__ == '__main__':
    pass
