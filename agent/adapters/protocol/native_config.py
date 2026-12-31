# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import hashlib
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
from protocol.schema.model_config import parse_model_options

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
    desktop_available: typing.Callable[[], bool] | None = None
    sky_server: typing.Callable[[], typing.Awaitable[dict[str, ThawedJsonValue] | None]] | None = None

    service_settings: typing.Callable[[], ThawedJsonValue] | None = None

    service_token: typing.Callable[[], typing.Awaitable[str | None]] | None = field(default=None, repr=False)
    server_url: str | None = None
    token_provider: typing.Callable[[str | None], typing.Awaitable[str]] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        """云端地址与取票入口必须成对提供，避免错误配置落入本地执行。"""
        if self.server_url == "" or (self.server_url is None) != (self.token_provider is None):
            raise ValueError("Cloud requires a server address and sign-in provider.")

    @property
    def cloud_host(self) -> str:
        """审批使用已选服务的地址，不以远端消息中的声明判断执行环境。"""
        return urlsplit(self.server_url).netloc if self.server_url else ""

    def thread_scope(self, cwd: str) -> str:
        """云端由服务端绑定工作区，更换本机启动目录时仍须定位原线程。"""
        return self.cloud_host or cwd

    def cloud(self, origin: str, token: typing.Callable[[str | None], typing.Awaitable[str]]) -> NativeRuntime:
        """仅继承本机存储根，在独立目录记录远端线程与回执。"""
        address = urlsplit(origin)
        if not address.hostname or address.username is not None or origin != f"https://{address.netloc}":
            raise ValueError("Cloud requires an HTTPS origin.")
        return NativeRuntime(
            None, self.home / "connections" / hashlib.sha256(origin.encode()).hexdigest(),
            server_url=f"wss://{address.netloc}/v1/eidos/ws", token_provider=token,
        )

    async def probe(self) -> None:
        """切换前完成远端握手与协议协商，不创建线程或执行模型请求。"""
        from protocol.eidos.client import (
            EidosClient,
            EidosError,
        )

        if not self.server_url:
            raise RuntimeError("Cloud is not configured.")
        config = await self.configure("", {}, None, operation="management")
        try:
            async with EidosClient(config) as client:
                await client.initialize()
        except (EidosError, OSError, ValueError) as error:
            raise RuntimeError("Cloud connection failed. Check the server and sign in again.") from error

    def skill_roots(self) -> tuple[Path, ...]:
        """按当前工作区的能力选择随附技能目录，技能发现和正文加载交给内核。"""
        if self.server_url or self.bundled_skills is None:
            return ()
        roots = [self.bundled_skills]
        if self.desktop_available and self.desktop_available():
            roots.append(self.bundled_skills.parent / "desktop")
        return tuple(path.resolve() for path in roots if path.is_dir())

    def mcp_revision(self) -> str | None:
        """取得当前工作区的内核连接版本，供会话判断连接能否复用。"""
        menu = self.mcp_menu() if self.mcp_menu else None
        return menu.connection_revision if menu else None

    def extensions(self, cwd: str, *, include_mcp: bool = True) -> dict[str, ThawedJsonValue]:
        """为一次新建、恢复或分支冻结扩展声明。"""
        if self.server_url or self.extension_settings is None:
            return {}
        approved, servers = self.extension_settings(cwd)
        menu = self.mcp_menu() if self.mcp_menu and include_mcp else None
        return {
            **hook_config(approved),
            **mcp_config(servers if include_mcp else None, menu.selections(servers) if menu else {}),
        }

    async def turn_extensions(
        self, cwd: str, *, bind_sky: typing.Callable[[dict[str, ThawedJsonValue]], None] | None = None,
    ) -> dict[str, ThawedJsonValue]:
        """合并本轮可用的独立 Sky 连接，保留用户配置和内核的工具发现。"""
        extensions = self.extensions(cwd)
        if self.server_url or self.sky_server is None:
            return extensions
        try:
            server = await self.sky_server()
        except (OSError, RuntimeError, ValueError):
            if self.on_warning:
                self.on_warning(cwd, "Could not install or verify Sky. Scripts and desktop actions are disabled for this turn.")
            return extensions
        if server is not None:
            servers = extensions.setdefault("mcp_servers", {})
            if not isinstance(servers, dict) or "cua_repl" in servers:
                raise ValueError("The MCP server name cua_repl conflicts with the built-in Sky connection.")
            if bind_sky is not None:
                server = dict(server)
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
        desktop_available: typing.Callable[[], bool] | None = None,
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
            skill_settings, extension_settings, mcp_menu, resolver, on_warning, on_skills, desktop_available, sky_server, service_settings,
            service_token=service_token,
        )

    def service_config(self, config: EidosConfig) -> dict[str, ThawedJsonValue]:
        """将服务路由交给内核，各服务独立认证，禁止密钥进入启动参数。"""
        routes = self.service_settings() if self.service_settings and not self.server_url else None
        if not isinstance(routes, dict) or config.env is None:
            return {}
        overrides: dict[str, ThawedJsonValue] = {}
        for service in ("search", "images"):
            profile = routes.get(service)
            if not isinstance(profile, dict):
                continue
            endpoint = str(profile["base_url"]).rstrip("/")
            url = urlsplit(endpoint)
            if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None or url.query or url.fragment:
                raise ValueError(f"services.{service} 需要不含凭据的服务根地址")
            alias = f"host_{service}"
            prefix = f"model_providers.{alias}."
            overrides[f"services.{service}"] = alias
            overrides[prefix + "name"] = profile["name"]
            overrides[prefix + "base_url"] = endpoint
            overrides[prefix + "request_max_retries"] = 0
            key = profile.get("apikey")
            if isinstance(key, str) and key:
                variable = f"AGENT_{service.upper()}_KEY"
                config.env[variable] = key
                overrides[prefix + "env_key"] = variable
            if service == "search":
                overrides["web_search"] = routes["web_search"]
            else:
                overrides["features.image_generation"] = True
                overrides["services.image_model"] = profile["model"]
        return overrides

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
        if self.server_url or (not self.resolver and (not self.binary or not self.binary.is_file())):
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
        if self.server_url:
            return ()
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
        if self.server_url:
            return {}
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
        """按轮冻结模型配置，模型密钥仅通过子进程环境传递。"""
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
        if self.server_url:
            return replace(config, server_url=self.server_url, token_provider=self.token_provider)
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
        selected = preferences.get("primary")
        primary = selected if isinstance(selected, dict) else {}
        provider = str(primary.get("provider") or "").strip()
        section = f"[model_providers.{provider}]" if provider else "model_provider"
        model = str(primary.get("model") or "").strip()
        endpoint = str(primary.get("base_url") or "").strip()
        needs_model = operation not in {"management", "shell"}
        if needs_model and (endpoint or primary.get("apikey")) and not model:
            raise ValueError(f"请在客户端 config.toml 的 {section} 中填写 model")
        # 用户命令也经由线程创建，需要提供模型服务声明，但不允许传入密钥。
        if (needs_model or operation == "shell" and endpoint) and primary.get("enabled"):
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
                options = parse_model_options(primary)
                capabilities: dict[str, bool | int] = {"apply_patch": options.get("apply_patch", True)}
                if "image_input" in options:
                    capabilities["image_input"] = options["image_input"]
                if "model_context_window" in options:
                    capabilities["context_window"] = options["model_context_window"]
                fields = ", ".join(f"{key} = {json.dumps(value)}" for key, value in capabilities.items())
                slug = json.dumps(model, ensure_ascii=False)
                overrides.append(prefix + f"models={{ {slug} = {{ {fields} }} }}")
                if "model_auto_compact_token_limit" in options:
                    overrides.append(f"model_auto_compact_token_limit={options['model_auto_compact_token_limit']}")
                key = primary.get("apikey") if needs_model else None
                if needs_model and not key and provider and self.active_preferences is not None:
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
        binary = await self.resolve_binary(KERNEL_VERSION)
        return replace(
            config, expected_version=KERNEL_VERSION, server_bin=str(binary), home=str(self.home),
            cwd=cwd, config_overrides=tuple(overrides), env=env,
        )


if __name__ == '__main__':
    pass
