# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import typing
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import (
    dataclass,
    replace,
)
from pathlib import Path
from uuid import uuid4

from agent.domain.mcp_authorization import (
    McpAuthorizationStatus,
    authorization_from_credentials,
)
from agent.domain.mcp_oauth import (
    McpOAuthBinding,
    McpOAuthCredentialView,
)
from agent.ports import McpRuntimeContext
from agent.ports.mcp_credentials import McpCredentialStore
from agent.ports.mcp_runtime import (
    McpControlRequest,
    McpControlResult,
    McpRuntimeSnapshot,
    McpServiceOutcome,
    McpServiceSnapshot,
    McpServicesBusy,
    McpSingleService,
)
from agent.ports.tool_runtime import ExternalToolGroupPort
from infrastructure.config.schema import validate_config
from infrastructure.errors import AppError
from infrastructure.mcp.external_group import ExternalMcpGroup
from infrastructure.mcp.catalog_cache import (
    ToolCatalogCache,
    configuration_identity,
)
from infrastructure.mcp.external_status import (
    ExternalMcpStatus,
    external_status_detail_from_exception,
)
from infrastructure.mcp.settings import (
    NormalizedMcpServer,
    normalize_mcp_servers,
)
from observability import observe


@dataclass(frozen=True, slots=True)
class _CredentialInspection:
    """保存一次本地查询及查询开始时的连接事实，由 runtime 拥有并随配置失效。

    相同代际仍可能产生新的成功或存储错误；只有连接事实未更新时才应用查询投影。
    """

    view: McpOAuthCredentialView
    observed: McpAuthorizationStatus | None


class ExternalMcpRuntime:
    """管理应用生命周期内的外部 MCP 连接和状态。"""

    def __init__(self, context: McpRuntimeContext, *, credential_store: McpCredentialStore | None = None) -> None:
        """绑定冻结的配置与生命周期回调。"""
        self._context = context
        self._credential_store = credential_store
        self._group: typing.Optional[ExternalMcpGroup] = None
        self._runtime_id = str(uuid4())
        self._workspace = context.config.workspace.resolve()
        self._configured: dict[str, NormalizedMcpServer] = {}
        self._credential_views: dict[McpOAuthBinding, _CredentialInspection] = {}
        self._last_start_snapshot: dict[str, typing.Any] = {}
        self._lifecycle_lock: asyncio.Lock = asyncio.Lock()
        self._accepting = True
        self._users: dict[str, int] = {}
        self._blocked: set[str] = set()
        self._idle = asyncio.Event()
        self._idle.set()
        self._catalog_cache = ToolCatalogCache()

    def _is_active(self) -> bool:
        """校验此实例仍可接收使用范围和建连结果。"""
        return self._accepting and self._context.config.workspace.resolve() == self._workspace

    def retire(self) -> None:
        """同步禁止新使用范围及迟到发布，已冻结引用继续由原消费者归还。"""
        self._accepting = False
        self._catalog_cache.clear()

    @contextmanager
    def use_tools(self, server: str | None = None) -> Iterator[ExternalToolGroupPort | None]:
        """原子冻结目录与引用；整个使用范围结束后才解除连接占用。"""
        group = self._group
        if not self._is_active() or group is None:
            yield None
            return
        keys = frozenset(
            item.config_key for item in group.service_snapshots
            if (item.state == "ready" or group.has_preview(item.config_key)) and item.config_key not in self._blocked
            and (server is None or item.tool_prefix == f"mcp__{server.strip()}__")
        )
        view = group.freeze_tools(keys)
        for key in keys:
            self._users[key] = self._users.get(key, 0) + 1
        if keys:
            self._idle.clear()
        try:
            yield view
        finally:
            view.release()
            for key in keys:
                count = self._users[key] - 1
                if count:
                    self._users[key] = count
                else:
                    del self._users[key]
            if not self._users:
                self._idle.set()

    @contextmanager
    def _block_services(self, keys: frozenset[str]) -> Iterator[None]:
        """不让出执行权地检查全部目标并禁止新引用，禁止只关闭未占用的部分。"""
        busy = tuple(sorted(key for key in keys if self._users.get(key, 0)))
        if busy:
            raise McpServicesBusy(busy)
        newly_blocked = keys - self._blocked
        self._blocked.update(newly_blocked)
        try:
            yield
        finally:
            self._blocked.difference_update(newly_blocked)

    @property
    def group(self) -> typing.Optional[ExternalMcpGroup]:
        """返回本实例持有的外部 MCP group，保留无可用连接时的失败事实。"""
        return self._group

    @property
    def started(self) -> bool:
        """返回外部 MCP 是否已经建立可用连接。"""
        return self._group is not None and self._group.started

    @property
    def runtime_id(self) -> str:
        """返回本实例不可复用的控制身份。"""
        return self._runtime_id

    @property
    def workspace(self) -> Path:
        """返回实例创建时冻结的工作区。"""
        return self._workspace

    def _load_servers(self) -> list[NormalizedMcpServer]:
        """校验完整服务配置并解析本工作区路径，失败不改变已持有连接。"""
        if self._context.config.workspace.resolve() != self._workspace:
            raise ValueError("MCP workspace is no longer active")
        config = self._context.config.load()
        raw = config.get("mcp_servers", {})
        validate_config({"mcp_servers": raw})
        servers = normalize_mcp_servers(raw)
        for server in servers:
            if server.get("transport") != "stdio":
                continue
            directory = Path(server.get("cwd") or ".").expanduser()
            cwd = (self._workspace / directory).resolve()
            server["cwd"] = str(cwd)
            command_path = Path(server.get("command", "")).expanduser()
            if command_path.parent != Path(".") or server.get("command", "").startswith(("./", ".\\")):
                # 保留命令本身的符号链接，虚拟环境解释器依靠入口路径选择依赖。
                server["command"] = str(cwd / command_path)
        self._configured = {server["config_key"]: server for server in servers}
        bindings = {server.get("oauth_binding") for server in servers}
        self._credential_views = {binding: view for binding, view in self._credential_views.items() if binding in bindings}
        return servers

    def _can_publish_server(self, server: NormalizedMcpServer) -> bool:
        """在迟到发布前重新核对有效配置，退休或配置失效不接受旧启动结果。"""
        if not self._is_active():
            return False
        try:
            self._load_servers()
        except (ValueError, OSError, AppError):
            return False
        current = self._configured.get(server["config_key"])
        return current is not None and configuration_identity(current) == configuration_identity(server)

    def _create_group(self) -> ExternalMcpGroup:
        """将同 runtime 的缓存借给逐连接 owner，缓存本身不拥有后台生命周期。"""
        return ExternalMcpGroup(
            can_publish=self._is_active, credential_store=self._credential_store,
            catalog_cache=self._catalog_cache, workspace=self._workspace,
            can_publish_server=self._can_publish_server,
            elicitation=self._context.elicitation,
        )

    async def _refresh_authorization(self, key: str | None = None) -> None:
        """在显式状态查询中读取本地凭据；不探测网络，退休或配置变更后不提交迟到结果。"""
        store = self._credential_store
        if store is None:
            return
        for server in tuple(self._configured.values()):
            if key is not None and server["config_key"] != key:
                continue
            binding = server.get("oauth_binding")
            if binding is None:
                continue
            group = self._group
            connection = next((item for item in group.service_snapshots if item.config_key == server["config_key"]), None) if group else None
            observed = connection.authorization if connection is not None else None
            view = await store.view(binding.target)
            if not self._is_active():
                raise RuntimeError("MCP runtime or workspace is no longer active")
            current = self._configured.get(server["config_key"])
            if current is not None and current.get("oauth_binding") == binding:
                previous = self._credential_views.get(binding)
                if previous is not None and previous.view.generation is not None and view.generation is not None and view.generation < previous.view.generation:
                    continue
                if previous is not None and previous.view.generation != view.generation:
                    self._catalog_cache.invalidate(server["config_key"])
                self._credential_views[binding] = _CredentialInspection(view, observed)

    def _snapshots(self) -> tuple[McpServiceSnapshot, ...]:
        """合并配置事实和连接事实，不由工具数量推断连接是否存在。"""
        group = self._group
        states = {item.config_key: item for item in group.service_snapshots} if group else {}
        for key, server in self._configured.items():
            current = states.get(key)
            states[key] = (
                replace(current, config_enabled=server["enabled"])
                if current is not None
                else McpServiceSnapshot(
                    key, f"mcp__{server['name']}__", server["enabled"], "stopped", server["transport"],
                    authorization=server.get("authorization", McpAuthorizationStatus()),
                )
            )
            binding = server.get("oauth_binding")
            inspection = self._credential_views.get(binding) if binding is not None else None
            if inspection is not None and (current is None or (group is not None and group.authorization_binding(key) == binding)):
                view = inspection.view
                authorization = states[key].authorization
                newer = view.generation is not None and authorization.generation is not None and view.generation > authorization.generation
                if current is None or authorization is inspection.observed or newer:
                    states[key] = replace(states[key], authorization=authorization_from_credentials(view, authorization))
        for key in states.keys() - self._configured.keys():
            states[key] = replace(states[key], config_enabled=None)
        return tuple(states.values())

    @property
    def service_snapshots(self) -> tuple[McpServiceSnapshot, ...]:
        """刷新本地配置投影，不进行初始化或网络探测。"""
        self._load_servers()
        owned = self._group.owned_keys if self._group is not None else frozenset()
        return tuple(item for item in self._snapshots() if item.config_enabled is not None or item.config_key in owned)

    @property
    def snapshot(self) -> McpRuntimeSnapshot:
        """配置不可读时保留已持有连接，错误由适配器统一脱敏。"""
        if not self._is_active():
            raise RuntimeError("MCP runtime or workspace is no longer active")
        try:
            services = self.service_snapshots
            error = None
        except (ValueError, OSError, AppError) as failure:
            group = self._group
            services = tuple(item for item in self._snapshots() if item.config_key in group.owned_keys) if group else ()
            error = external_status_detail_from_exception(failure)
        return McpRuntimeSnapshot(self._runtime_id, str(self._workspace), services, error)

    async def control(self, request: McpControlRequest, *, defer_activity_stop: bool = False) -> McpControlResult:
        """按冻结身份执行明确范围，并在同一生命周期锁内取得批次前后事实。"""
        if isinstance(request.target, McpSingleService):
            result = await self._control_service(request, defer_activity_stop=defer_activity_stop)
            return McpControlResult(request, (result,))
        if request.action == "status":
            if not self._is_active() or request.runtime_id != self._runtime_id or request.workspace != str(self._workspace):
                raise RuntimeError("MCP runtime or workspace is no longer active")
            snapshot = self.snapshot
            if snapshot.config_error is None:
                await self._refresh_authorization()
                snapshot = self.snapshot
            return McpControlResult(request, tuple(
                McpServiceOutcome(item.config_key, "unchanged", item, snapshot.config_error)
                for item in snapshot.services
            ))
        async with self._lifecycle_lock:
            if not self._is_active() or request.runtime_id != self._runtime_id or request.workspace != str(self._workspace):
                raise RuntimeError("MCP runtime or workspace is no longer active")
            before = {item.config_key: item for item in self.snapshot.services}
            action = request.action
            if action in ("start", "force"):
                await self._start_unlocked(self._load_servers(), include_disabled=action == "force", defer_activity_stop=defer_activity_stop)
            elif action == "restart":
                await self._restart_unlocked(defer_activity_stop=defer_activity_stop)
            elif action == "stop":
                await self._stop_services_unlocked()
            after = {item.config_key: item for item in self.snapshot.services}
            outcomes: list[McpServiceOutcome] = []
            for key in before.keys() | after.keys():
                previous = before.get(key)
                current = after.get(key)
                if current is None and previous is not None:
                    current = replace(previous, state="stopped", tools=(), discovered=0, filtered=0, connection_error=None)
                if current is None:
                    continue
                if action in ("start", "force") and previous is not None and previous.state == "ready" and current.state == "ready":
                    outcome = McpServiceOutcome(key, "unchanged", current)
                elif current.state == "failed":
                    outcome = McpServiceOutcome(key, "failed", current, current.connection_error)
                elif current.config_enabled is False and current.state == "stopped" and action in ("start", "restart"):
                    outcome = McpServiceOutcome(key, "disabled", current)
                else:
                    changed = action == "restart" or previous != current
                    outcome = McpServiceOutcome(key, "applied" if changed else "unchanged", current)
                outcomes.append(outcome)
            return McpControlResult(request, tuple(sorted(outcomes, key=lambda item: item.config_key)))

    async def _control_service(self, request: McpControlRequest, *, defer_activity_stop: bool) -> McpServiceOutcome:
        """串行执行单服务生命周期动作，保留其他连接及原有启动活动展示。"""
        if not isinstance(request.target, McpSingleService):
            raise TypeError("Single MCP control requires a single service target")
        if request.action == "status":
            key = request.target.config_key
            if not self._is_active() or request.runtime_id != self._runtime_id or request.workspace != str(self._workspace):
                return McpServiceOutcome(key, "failed", None, "MCP runtime or workspace is no longer active")
            try:
                self._load_servers()
                await self._refresh_authorization(key)
            except (ValueError, OSError, AppError) as error:
                snapshot = next((item for item in self._snapshots() if item.config_key == key), None)
                return McpServiceOutcome(key, "unchanged" if snapshot is not None else "failed", snapshot, external_status_detail_from_exception(error))
            snapshot = next((item for item in self._snapshots() if item.config_key == key), None)
            if snapshot is None:
                return McpServiceOutcome(key, "failed", None, "MCP service target no longer exists")
            return McpServiceOutcome(key, "unchanged", snapshot)
        async with self._lifecycle_lock:
            key = request.target.config_key
            if (
                not self._is_active()
                or request.runtime_id != self._runtime_id
                or request.workspace != str(self._workspace)
                or self._context.config.workspace.resolve() != self._workspace
            ):
                return McpServiceOutcome(key, "failed", None, "MCP runtime or workspace is no longer active")
            try:
                self._load_servers()
            except (ValueError, OSError, AppError) as error:
                snapshot = next((item for item in self._snapshots() if item.config_key == key), None)
                if request.action != "stop" or snapshot is None:
                    return McpServiceOutcome(key, "failed", snapshot, external_status_detail_from_exception(error))
            snapshot = next((item for item in self._snapshots() if item.config_key == key), None)
            server = self._configured.get(key)
            if snapshot is None:
                return McpServiceOutcome(key, "failed", None, "MCP service target no longer exists")
            if request.action in ("start", "force", "restart") and server is None:
                return McpServiceOutcome(key, "failed", snapshot, "MCP service is missing from configuration")
            if request.action in ("start", "force") and snapshot.state == "ready":
                return McpServiceOutcome(key, "unchanged", snapshot)
            if request.action == "start" and snapshot.config_enabled is False:
                return McpServiceOutcome(key, "disabled", snapshot)
            if request.action == "stop" and snapshot.state == "stopped":
                return McpServiceOutcome(key, "unchanged", snapshot)
            group = self._group
            if group is None:
                group = self._create_group()
                self._group = group
            try:
                if server is not None and request.action in ("start", "force", "restart"):
                    prefix = f"mcp__{server['name']}__"
                    if any(item.config_key != key and item.tool_prefix == prefix and item.config_key in group.owned_keys for item in group.service_snapshots):
                        raise ValueError("MCP tool prefix conflicts with an existing service")
                with self._block_services(frozenset({key})):
                    if request.action in ("stop", "restart") or key in group.owned_keys:
                        await group.stop_service(key)
                    if request.action == "stop":
                        return McpServiceOutcome(key, "applied", self._service_snapshot(key))
                    if server is None:
                        raise ValueError("MCP service is missing from configuration")
                    if request.action == "restart" and not server["enabled"]:
                        return McpServiceOutcome(key, "disabled", self._service_snapshot(key))
                    effective = server.copy()
                    effective["enabled"] = True
                    status = ExternalMcpStatus([effective], scope_label=key)
                    try:
                        await self._context.start_activity(status.snapshot)
                        connected = await group.start_service(effective, status)
                    finally:
                        status.finish_unresolved()
                        self._last_start_snapshot = status.snapshot()
                        if not defer_activity_stop:
                            await self._context.await_cleanup(self._context.stop_activity("external_mcp", settle=False))
                    snapshot = self._service_snapshot(key)
                    return McpServiceOutcome(
                        key, "applied" if connected else "failed", snapshot,
                        None if connected else snapshot.connection_error,
                    )
            except asyncio.CancelledError:
                snapshot = self._service_snapshot(key)
                if request.action == "stop" and snapshot.state == "stopped":
                    return McpServiceOutcome(key, "applied", snapshot)
                raise
            except McpServicesBusy as error:
                return McpServiceOutcome(key, "busy", self._service_snapshot(key), str(error))
            except (ValueError, RuntimeError, OSError, AppError) as error:
                return McpServiceOutcome(key, "failed", self._service_snapshot(key), external_status_detail_from_exception(error))

    def _service_snapshot(self, key: str) -> McpServiceSnapshot:
        """取得本次已校验目标的最新不可变事实。"""
        return next(item for item in self._snapshots() if item.config_key == key)

    @property
    def last_start_snapshot(self) -> dict[str, typing.Any]:
        """返回最近一次外部 MCP 启动的最终状态。"""
        snapshot = self._last_start_snapshot
        if not snapshot:
            return {}
        return {
            **snapshot,
            "items": [
                dict(item)
                for item in list(snapshot.get("items") or [])
                if isinstance(item, dict)
            ],
        }

    async def start(
        self,
        *,
        include_disabled: bool = False,
        defer_activity_stop: bool = False,
    ) -> None:
        """读取完整配置并补齐缺失连接，保持已有连接身份不变。"""
        async with self._lifecycle_lock:
            if not self._is_active():
                raise RuntimeError("MCP runtime or workspace is no longer active")
            await self._start_unlocked(
                self._load_servers(),
                include_disabled=include_disabled,
                defer_activity_stop=defer_activity_stop,
            )

    async def _start_unlocked(
        self,
        servers: list[NormalizedMcpServer],
        *,
        include_disabled: bool = False,
        defer_activity_stop: bool = False,
    ) -> None:
        """校验补启动目标，在批次执行期间阻止目标产生新引用。"""
        ready = {item.config_key for item in self._snapshots() if item.state == "ready"}
        servers = [server for server in servers if server["config_key"] not in ready and (include_disabled or server["enabled"])]
        group = self._group
        if group is not None:
            for server in servers:
                if any(
                    item.config_key != server["config_key"]
                    and item.tool_prefix == f"mcp__{server['name']}__"
                    and item.config_key in group.owned_keys
                    for item in group.service_snapshots
                ):
                    raise ValueError("MCP tool prefix conflicts with an existing service")
        if not servers:
            return
        await self._refresh_authorization()
        enriched: list[NormalizedMcpServer] = []
        for server in servers:
            current = server.copy()
            binding = server.get("oauth_binding")
            inspection = self._credential_views.get(binding) if binding is not None else None
            if inspection is not None:
                current["authorization"] = authorization_from_credentials(inspection.view, server.get("authorization", McpAuthorizationStatus()))
            enriched.append(current)
        servers = enriched
        if group is not None:
            pending = {item.config_key for item in group.service_snapshots if item.state == "starting"}
            servers = [server for server in servers if server["config_key"] not in pending or not group.matches_startup(server)]
        if not servers:
            return
        if include_disabled:
            servers = [
                {
                    **server,
                    "enabled": True
                }
                for server in servers
            ]
        with self._block_services(frozenset(server["config_key"] for server in servers)):
            await self._start_batch(servers, defer_activity_stop=defer_activity_stop)

    async def _start_batch(
        self, servers: list[NormalizedMcpServer], *, defer_activity_stop: bool,
    ) -> None:
        """沿用启动活动展示，由连接组负责本批发布及失败回收。"""
        self._last_start_snapshot = {}
        observe(
            "external_mcp.start",
            configured=len(servers),
        )

        status: ExternalMcpStatus = ExternalMcpStatus(servers, scope_label="all services")
        external_anim_started: bool = False
        group: ExternalMcpGroup | None = None

        try:
            if status.visible:
                await self._context.start_activity(status.snapshot)
                external_anim_started = True

            group = self._group
            if group is None:
                group = self._create_group()
                self._group = group
            await group.start(servers, status=status, allow_background=True)

        except BaseException as exc:
            status.finish_unresolved(external_status_detail_from_exception(exc))

            observe(
                "external_mcp.start.failed",
                level="WARNING",
                error=external_status_detail_from_exception(exc),
            )
            raise
        finally:
            if external_anim_started and not defer_activity_stop:
                await self._context.await_cleanup(self._context.stop_activity(
                    "external_mcp",
                    settle=False,
                ))
            self._last_start_snapshot = status.snapshot()

            items = list(self._last_start_snapshot.get("items") or [])

            states: dict[str, int] = {}

            for item in items:
                if not isinstance(item, dict):
                    continue
                state = str(item.get("state") or "unknown")
                states[state] = states.get(state, 0) + 1

            observe(
                "external_mcp.start.complete",
                configured=len(servers),
                connected=self.started,
                states=states,
            )

    async def stop(self) -> None:
        """最终释放先拒绝新引用，再等待使用范围归还并收束连接。"""
        self.retire()
        await self._context.await_cleanup(self._finish_stop())

    async def _finish_stop(self) -> None:
        """在取消清理保护内等待消费者与已有管理动作完成。"""
        async with self._lifecycle_lock:
            await self._idle.wait()
            await self._stop_unlocked()

    async def stop_services(self) -> None:
        """全量交互停止在任何拆除前检查全部引用，不以最终释放绕过门禁。"""
        async with self._lifecycle_lock:
            await self._stop_services_unlocked()

    async def _stop_services_unlocked(self) -> None:
        """在已持有管理锁时执行全停门禁和不可中途放弃的资源释放。"""
        if not self._is_active():
            raise RuntimeError("MCP runtime or workspace is no longer active")
        keys = frozenset(self._users) | (self._group.owned_keys if self._group is not None else frozenset())
        with self._block_services(keys):
            try:
                await self._stop_unlocked()
            except asyncio.CancelledError:
                if self._group is not None:
                    raise

    async def _stop_unlocked(self) -> None:
        """在生命周期锁内关闭外部 MCP。"""
        group = self._group
        if group is not None:
            await self._context.await_cleanup(self._release_group(group))

        if group is not None:
            observe("external_mcp.stopped")

    async def _release_group(self, group: ExternalMcpGroup) -> None:
        """释放成功后再解除持有；失败时保留资源，供最终关闭重试。"""
        await group.close()
        if self._group is group:
            self._group = None

    async def restart(
        self,
        *,
        defer_activity_stop: bool = False
    ) -> None:
        """重新读取配置并刷新外部 MCP 连接。"""
        observe("external_mcp.restart")
        async with self._lifecycle_lock:
            await self._restart_unlocked(defer_activity_stop=defer_activity_stop)

    async def _restart_unlocked(self, *, defer_activity_stop: bool) -> None:
        """在管理锁内先校验配置，再完整收束旧连接并重建启用服务。"""
        if not self._is_active():
            raise RuntimeError("MCP runtime or workspace is no longer active")
        servers = self._load_servers()
        keys = frozenset(self._users) | (self._group.owned_keys if self._group is not None else frozenset())
        with self._block_services(keys):
            await self._stop_unlocked()
            await self._start_unlocked(servers, defer_activity_stop=defer_activity_stop)


if __name__ == '__main__':
    pass
