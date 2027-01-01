# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import json
import os
import sys
import tomllib
import typing
from dataclasses import (
    dataclass,
    field,
    replace,
)
from pathlib import Path
from urllib.parse import urlsplit

from agent.adapters.protocol.native_extensions import (
    hook_config,
    mcp_config,
)
from agent.application.config.settings import (
    AgentSettings,
    FeatureSettings,
)
from agent.application.config.skills import (
    SkillSelection,
    SkillSpec,
)
from metadata import const
from protocol.schema.model_config import ModelProvider

if typing.TYPE_CHECKING:
    from protocol.eidos.client import (
        EidosConfig,
        EidosClient,
        ReceiptStore,
    )
    from agent.domain.hooks import HookDefinitionConfig
    from agent.ports.mcp_runtime import McpRuntime
    from agent.protocol.json_value import ThawedJsonValue


# 交互截止后，给撤销表单和发送拒绝答复保留独立的清理窗口。
HOST_CALLBACK_TIMEOUT_SEC = 35 * 60
_CALLBACK_CLEANUP_SEC = 30


@dataclass(frozen=True, slots=True)
class NativeRuntime:
    """选择内核连接方式，按服务端点隔离线程绑定与回执。"""

    binary: Path | None
    home: Path
    active_preferences: typing.Callable[[], typing.Mapping[str, ThawedJsonValue]] | None = None
    bundled_skills: Path | None = None
    skill_settings: typing.Callable[[], ThawedJsonValue] | None = None

    extension_settings: typing.Callable[[str], tuple[tuple[HookDefinitionConfig, ...], ThawedJsonValue]] | None = None
    mcp_menu: typing.Callable[[], McpRuntime | None] | None = None
    resolver: typing.Callable[[str], typing.Awaitable[Path]] | None = None
    on_warning: typing.Callable[[str, str], None] | None = None
    on_skills: typing.Callable[[str, tuple[SkillSpec, ...]], None] | None = None
    sky_server: typing.Callable[[], typing.Awaitable[dict[str, ThawedJsonValue] | None]] | None = None

    service_settings: typing.Callable[[], ThawedJsonValue] | None = None

    service_token: typing.Callable[[], typing.Awaitable[str | None]] | None = field(default=None, repr=False)

    def skill_roots(self) -> tuple[Path, ...]:
        """只注册本地随附的通用技能。设备能力和用法由已连接的工具声明。"""
        if self.bundled_skills is None or not self.bundled_skills.is_dir():
            return ()
        return (self.bundled_skills.resolve(),)

    def mcp_revision(self) -> str | None:
        """取得当前工作区的内核连接版本，供会话判断连接能否复用。"""
        menu = self.mcp_menu() if self.mcp_menu else None
        return menu.connection_revision if menu else None

    def extensions(self, cwd: str, *, include_mcp: bool = True) -> dict[str, ThawedJsonValue]:
        """为一次新建、恢复或分支冻结扩展声明。"""
        if self.extension_settings is None:
            return {}
        approved, servers = self.extension_settings(cwd)
        menu = self.mcp_menu() if self.mcp_menu and include_mcp else None
        return {
            **hook_config(approved),
            **mcp_config(servers if include_mcp else None, menu.selections(servers) if menu else {}),
        }

    async def turn_extensions(
        self, cwd: str, *, server_bin: str, bind_sky: typing.Callable[[dict[str, ThawedJsonValue]], None],
    ) -> dict[str, ThawedJsonValue]:
        """从本轮核验的内核目录绑定 Sky 沙箱执行器，保留用户配置和内核的工具发现。"""
        extensions = self.extensions(cwd)
        if self.sky_server is None:
            return extensions
        try:
            server = await self.sky_server()
            if server is None:
                return extensions
            name = "agent-runtime-exec-server.exe" if sys.platform == "win32" else "agent-runtime-exec-server"
            executor = Path(server_bin).with_name(name)
            if not executor.is_absolute() or executor.is_symlink() or not executor.is_file():
                raise ValueError("Missing Eidos sandbox executor")
            env = server.get("env", {})
            if not isinstance(env, dict):
                raise ValueError("Invalid Sky environment")
        except (OSError, RuntimeError, ValueError):
            if self.on_warning:
                self.on_warning(cwd, "Could not install or verify Sky. Scripts and desktop actions are disabled for this turn.")
            return extensions
        servers = extensions.setdefault("mcp_servers", {})
        if not isinstance(servers, dict) or "cua_repl" in servers:
            raise ValueError("The MCP server name cua_repl conflicts with the built-in Sky connection.")
        launch = {**env, "SKY_EXEC_SERVER": str(executor)}
        if launch.get("SKY_COMPUTER_SCOPE") == "desktop":
            launch["SKY_HOST_PID"] = str(os.getpid())
        server = {**server, "env": launch}
        bind_sky(server)
        servers["cua_repl"] = server
        return extensions

    @classmethod
    def discover(
        cls, root: Path, state: Path, *,
        active_preferences: typing.Callable[[], typing.Mapping[str, ThawedJsonValue]] | None = None,
        skill_settings: typing.Callable[[], ThawedJsonValue] | None = None,
        extension_settings: typing.Callable[[str], tuple[tuple[HookDefinitionConfig, ...], ThawedJsonValue]] | None = None,
        mcp_menu: typing.Callable[[], McpRuntime | None] | None = None,
        resolver: typing.Callable[[str], typing.Awaitable[Path]] | None = None,
        on_warning: typing.Callable[[str, str], None] | None = None,
        on_skills: typing.Callable[[str, tuple[SkillSpec, ...]], None] | None = None,
        sky_server: typing.Callable[[], typing.Awaitable[dict[str, ThawedJsonValue] | None]] | None = None,
        service_settings: typing.Callable[[], ThawedJsonValue] | None = None,
        service_token: typing.Callable[[], typing.Awaitable[str | None]] | None = None,
    ) -> NativeRuntime:
        """组合根提供安装器时只使用其验证的程序，源码开发可指定绝对路径。"""
        configured = os.environ.get("EIDOS_SERVER_BIN") if resolver is None else None
        if configured and not Path(configured).is_absolute():
            raise ValueError("EIDOS_SERVER_BIN 必须是绝对路径")
        binary = Path(configured) if configured else None
        home = Path(os.environ.get("EIDOS_HOME") or state / "kernel").expanduser().resolve()
        return cls(
            binary, home, active_preferences, root / const.SCHEMATIC / "skills" / "bundled",
            skill_settings, extension_settings, mcp_menu, resolver, on_warning, on_skills, sky_server, service_settings,
            service_token=service_token,
        )

    def service_config(self, config: EidosConfig) -> dict[str, ThawedJsonValue]:
        """按原生服务名称引用供应商，密钥仅在发送线程请求时合入。"""
        settings = self.service_settings() if self.service_settings else None
        if not isinstance(settings, dict):
            return {}
        routes = settings.get("services")
        providers = settings.get("model_providers")
        overrides: dict[str, ThawedJsonValue] = {}
        if "web_search" in settings:
            overrides["web_search"] = settings["web_search"]
        if not isinstance(routes, dict) or not isinstance(providers, dict):
            return overrides
        for service in ("search", "images"):
            name = routes.get(service)
            if not isinstance(name, str):
                continue
            profile = providers.get(name)
            if not isinstance(profile, dict):
                raise ValueError(f"services.{service} requires a configured provider")
            self._check_endpoint(profile.get("base_url"))
            overrides[f"services.{service}"] = name
            for key, value in {"name": name, **profile}.items():
                path = f"model_providers.{name}.{key}"
                if key == "experimental_bearer_token":
                    config.thread_config[path] = value
                else:
                    overrides[path] = value
            if service == "images":
                overrides["features.image_generation"] = True
                overrides["services.image_model"] = routes["image_model"]
        return overrides

    @staticmethod
    def _check_endpoint(endpoint: ThawedJsonValue) -> None:
        """凭据只允许发往无内嵌认证、查询参数或片段的模型服务地址。"""
        url = urlsplit(endpoint if isinstance(endpoint, str) else "")
        if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None or url.query or url.fragment:
            raise ValueError("请配置不含凭据的模型服务根地址 base_url")

    def _model_overrides(
        self, preferences: typing.Mapping[str, ThawedJsonValue], config: EidosConfig, *, shell: bool,
    ) -> list[str]:
        """原样传递选中的原生模型配置，密钥只在创建或恢复线程时发送。"""
        name = preferences.get("model_provider")
        providers = preferences.get("model_providers")
        profile = providers.get(name) if isinstance(name, str) and isinstance(providers, dict) else None
        model = preferences.get("model")
        if not isinstance(name, str) or not name or not isinstance(profile, dict) or not profile.get("base_url"):
            if shell:
                return []
            if isinstance(profile, dict) and profile.get("experimental_bearer_token"):
                raise ValueError("请为模型密钥指定服务地址 base_url")
            if not (self.home / "config.toml").is_file():
                fields = "base_url" if model else "model 和 base_url"
                raise ValueError(f"请在客户端 config.toml 中填写 {fields}，运行 doctor 可查看配置路径")
            return ["model=" + json.dumps(model)] if model else []
        if not model and not shell:
            raise ValueError("请在客户端 config.toml 中填写 model")
        if not all(char.isascii() and (char.isalnum() or char in "_-") for char in name):
            raise ValueError("模型供应商标识无效")
        self._check_endpoint(profile.get("base_url"))
        ModelProvider.model_validate(profile)
        prefix = f"model_providers.{name}."
        result = [
            f"{field}=" + json.dumps(preferences[field], ensure_ascii=False)
            for field in ("model_provider", "model", "model_reasoning_effort", "model_context_window",
                          "model_auto_compact_token_limit") if preferences.get(field)
        ]
        for field, value in {"name": name, **profile}.items():
            if field == "experimental_bearer_token":
                continue
            if field == "models":
                # 点路径会把带版本号的模型标识分段，使用原生配置表保留精确标识。
                config.thread_config[prefix + field] = value
            else:
                result.append(prefix + field + "=" + json.dumps(value, ensure_ascii=False))
        if not shell:
            token = profile.get("experimental_bearer_token")
            if token is None and self.active_preferences is not None:
                live = self.active_preferences().get("model_providers")
                current = live.get(name) if isinstance(live, dict) else None
                if isinstance(current, dict) and all(
                    current.get(key) == profile.get(key) for key in ("base_url", "wire_api")
                ):
                    token = current.get("experimental_bearer_token")
            if isinstance(token, str) and token:
                config.thread_config[prefix + "experimental_bearer_token"] = token
        return result

    async def resolve_binary(self, kernel_version: str) -> Path:
        """为这次连接取得版本匹配的本机入口，不在进程搜索路径中查找。"""
        binary = await self.resolver(kernel_version) if self.resolver else self.binary
        if binary is None or not binary.is_absolute() or not binary.is_file():
            raise FileNotFoundError("缺少本地执行内核")
        return binary

    async def _register_skills(self, client: EidosClient) -> None:
        """为当前内核进程登记产品随附的技能目录。"""
        from protocol.schema.eidos import SkillsExtraRootsSetResponse

        roots = self.skill_roots()
        if roots:
            await client.request(
                "skills/extraRoots/set", {"extraRoots": [str(root) for root in roots]},
                response_model=SkillsExtraRootsSetResponse,
            )

    async def _catalog(self, client: EidosClient, cwd: str) -> tuple[SkillSpec, ...]:
        """从指定工作区的内核目录读取本地技能，保留内核禁用状态。"""
        from protocol.schema.eidos import SkillsListResponse

        catalog = await client.request(
            "skills/list", {"cwds": [cwd], "forceReload": True}, response_model=SkillsListResponse,
        )
        if len(catalog.data) != 1 or Path(catalog.data[0].cwd).resolve() != Path(cwd).resolve():
            raise ValueError("无法核对当前工作区的技能目录")
        result = []
        roots = self.skill_roots()
        for skill in catalog.data[0].skills:
            entry = Path(skill.path.root)
            if not entry.is_absolute() or not skill.enabled:
                continue
            source = "project" if skill.scope.value == "repo" else "user"
            if any(entry.is_relative_to(root) for root in roots):
                source = "bundled"
            result.append(SkillSpec(skill.name, skill.description, source, entry.parent, entry))
        return tuple(result)

    async def list_skills(self, cwd: str) -> tuple[SkillSpec, ...]:
        """为选择界面读取内核技能，无需发起模型请求或携带供应商凭据。"""
        if not self.resolver and (not self.binary or not self.binary.is_file()):
            return ()
        from protocol.eidos.client import (
            EidosError,
            EidosClient,
            ReceiptStore,
        )

        with ReceiptStore() as store:
            config = await self.configure(cwd, {}, store, operation="management")
            try:
                async with EidosClient(config) as client:
                    await client.initialize()
                    await self._register_skills(client)
                    return await self.skill_catalog(client, cwd)
            except EidosError as error:
                raise RuntimeError("无法读取内核技能目录") from error

    async def skill_catalog(self, client: EidosClient, cwd: str) -> tuple[SkillSpec, ...]:
        """统一首次加载和目录变化时的工作区优先级与同名去重规则。"""
        catalog = await self._catalog(client, cwd)
        priority = {"project": 0, "user": 1, "bundled": 2}
        unique: dict[str, SkillSpec] = {}
        for skill in sorted(catalog, key=lambda item: priority[item.source]):
            unique.setdefault(skill.name.strip().casefold(), skill)
        return tuple(unique.values())

    async def skills_config(self, client: EidosClient, cwd: str) -> dict[str, ThawedJsonValue]:
        """按内核实际发现的路径应用用户选择，正文及索引由内核加载。"""
        await self._register_skills(client)
        return await self.current_skill_rules(client, cwd)

    async def current_skill_rules(self, client: EidosClient, cwd: str) -> dict[str, ThawedJsonValue]:
        """提交前核对内核发现的新路径，避免复用连接时新增技能越过名称筛选。"""
        selection = SkillSelection.parse(self.skill_settings() if self.skill_settings else None)
        if not selection.enabled and not selection.disabled:
            return {}
        disabled = {
            str(skill.entry) for skill in await self._catalog(client, cwd) if not selection.allows(skill.name)
        }
        rules: list[ThawedJsonValue] = [
            {"path": path, "enabled": False} for path in sorted(disabled)
        ]
        return {"skills.config": rules} if rules else {}

    def conversation_instructions(self) -> str:
        """合并产品默认表达和本地指令，避免线程参数覆盖内核配置。"""
        defaults = (
            f"你是 {const.APP_DESC}，用户的 AI 助手。\n"
            "默认先说结论，简洁直接，省去寒暄和重复。按用户要求调整详略。"
        )
        path = self.home / "config.toml"
        if not path.is_file():
            return defaults
        with path.open("rb") as stream:
            custom = tomllib.load(stream).get("developer_instructions")
        return f"{defaults}\n{custom}" if isinstance(custom, str) and custom.strip() else defaults

    def _windows_sandbox_configured(self) -> bool:
        """保留内核状态目录里显式配置的 Windows 沙箱后端。"""
        path = self.home / "config.toml"
        if not path.is_file():
            return False
        with path.open("rb") as stream:
            windows = tomllib.load(stream).get("windows")
        return isinstance(windows, dict) and "sandbox" in windows

    async def configure(
        self,
        cwd: str,
        preferences: typing.Mapping[str, ThawedJsonValue],
        receipts: ReceiptStore | None,
        *,
        operation: typing.Literal["turn", "shell", "compact", "fork", "management"] = "turn",
        user_input: bool = False,
        features: FeatureSettings = FeatureSettings(),
        agents: AgentSettings = AgentSettings(),
    ) -> EidosConfig:
        """按轮冻结原生模型配置，分离进程启动参数和线程私有字段。"""
        from protocol.eidos.client import (
            EidosConfig,
            KERNEL_VERSION,
        )

        is_turn = operation in {"turn", "shell"}
        can_ask = is_turn and user_input
        required = ("approvals",) if is_turn else ()
        if can_ask:
            required += ("userInput",)
        config = EidosConfig(
            required_capabilities=required,
            tool_capabilities={"dynamicTools": False, "userInput": can_ask, "approvals": True} if is_turn else None,
            callback_timeout=HOST_CALLBACK_TIMEOUT_SEC + _CALLBACK_CLEANUP_SEC, receipts=receipts,
        )
        env = {
            key: value for key, value in os.environ.items()
            if key.upper() in {
                "HOME", "USER", "PATH", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL",
                "SHELL", "USERPROFILE", "SYSTEMROOT", "LOCALAPPDATA", "APPDATA",
                "COMSPEC", "PATHEXT", "AGENT_CA_CERTIFICATE",
            }
        }
        overrides = [
            "analytics.enabled=false", "check_for_update_on_startup=false", "feedback.enabled=false",
            "tools.update_plan.enabled=true",
            "skills.bundled.enabled=false",
            f"agents.enabled={str(is_turn and features.subagents).lower()}",
            f"features.multi_agent_v2.enabled={str(is_turn and features.subagents).lower()}",
            f"agents.max_concurrent_threads_per_session={agents.max_concurrent_threads_per_session}",
            f"agents.max_depth={agents.max_depth}",
            f"features.request_permissions_tool={str(is_turn and features.request_permissions_tool).lower()}",
            f"features.exec_permission_approvals={str(is_turn and features.exec_permission_approvals).lower()}",
        ]
        if can_ask:
            overrides.append("features.default_mode_request_user_input=true")
        # Windows 的读写策略与执行后端独立。缺少后端时，即使只读命令也会被拒绝。
        if sys.platform == "win32" and not self._windows_sandbox_configured():
            overrides.append('windows.sandbox="unelevated"')
        if operation != "management":
            overrides.extend(self._model_overrides(preferences, config, shell=operation == "shell"))
        binary = await self.resolve_binary(KERNEL_VERSION)
        return replace(
            config, expected_version=KERNEL_VERSION, server_bin=str(binary), home=str(self.home),
            cwd=cwd, config_overrides=tuple(overrides), env=env,
        )


if __name__ == '__main__':
    pass
