# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import tomllib
import typing
from dataclasses import (
    dataclass,
    field,
    replace,
)
from pathlib import Path

from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_extensions import (
    project_server_status,
    project_servers,
    with_mcp_environment,
)
from agent.adapters.protocol.native_history import (
    final_reply_item,
    recent_turns,
    recorded_turn,
)
from agent.application.config.skills import SkillSelection
from agent.application.turns.transcript import record_turn_finished
from agent.domain.transcripts import (
    TranscriptEntry,
    TranscriptReplay,
)
from agent.ports.conversation import (
    ConfirmedTurn,
    ConversationHistoryPort,
)
from agent.ports.session_deletion import (
    ThreadDeletionReceipt,
    ThreadDeletionRequest,
    ThreadDeletionError,
)
from agent.ports.transcript import TranscriptFactory
from agent.protocol.commands import (
    ConversationForkReceipt,
    ForkPrompt,
    SteerTurnInput,
    TurnCoordinates,
)
from protocol.schema.identifiers import (
    new_cid,
    new_sid,
)


if typing.TYPE_CHECKING:
    from protocol.eidos.client import (
        EidosConfig,
        EidosClient,
        ReceiptStore,
    )
    from protocol.eidos.requests import ServerReply
    from protocol.schema.eidos import (
        ThreadResumeResponse,
        ThreadStartResponse,
    )
    from agent.adapters.protocol.native_callbacks import (
        HostCallbacks,
        Payload,
    )
    from agent.protocol.json_value import ThawedJsonValue


@dataclass(frozen=True, slots=True)
class ThreadBinding:
    """在同一宿主状态目录持久关联工作区、会话和内核线程。"""

    home: Path
    cwd: str
    cid: str
    sid: str

    def resolve(self, candidate: str | None = None) -> str | None:
        """首次绑定采用唯一约束，竞争失败的调用不能向另一线程提交。"""
        with contextlib.closing(sqlite3.connect(self.home / "threads.sqlite3")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS threads (cwd TEXT, cid TEXT, sid TEXT, tid TEXT NOT NULL, PRIMARY KEY(cwd,cid,sid))")
            key = (self.cwd, self.cid, self.sid)
            if candidate:
                db.execute("INSERT INTO threads VALUES (?,?,?,?)", (*key, candidate))
            row = db.execute("SELECT tid FROM threads WHERE cwd=? AND cid=? AND sid=?", key).fetchone()
            return str(row[0]) if row else None

    def discard(self, tid: str) -> None:
        """仅撤销明确拒收首条输入的空线程，不触碰已由另一线程接管的绑定。"""
        with contextlib.closing(sqlite3.connect(self.home / "threads.sqlite3")) as db, db:
            db.execute(
                "DELETE FROM threads WHERE cwd=? AND cid=? AND sid=? AND tid=?",
                (self.cwd, self.cid, self.sid, tid),
            )


def _history_messages(history: ConversationHistoryPort, sid: str) -> typing.Iterator[TranscriptEntry]:
    """只复制可用于对话的用户和助手消息，拒收的输入不得借导入或分支重新投递。"""
    entries = tuple(entry for entry in history.read_transcript(sid) if entry.session_id == sid)
    excluded: set[str] = set()
    for entry in entries:
        if not entry.turn_id or entry.actor != "system":
            continue
        if entry.event == "turn.started" and entry.payload.get("client_message_id") == entry.turn_id:
            excluded.add(entry.turn_id)
        elif entry.event in {"turn.completed", "turn.interrupted", "turn.failed"}:
            if entry.payload.get("input_rejected") is True:
                excluded.add(entry.turn_id)
            else:
                excluded.discard(entry.turn_id)
    for entry in TranscriptReplay(entries).build():
        if entry.event == "message.created" and entry.actor in ("user", "assistant") and entry.turn_id not in excluded:
            yield entry


@dataclass(slots=True, repr=False)
class NativeConnection:
    """由会话适配器独占进程和回执库，空闲时不持有前端或审批回调。"""

    config: EidosConfig
    settings: Payload
    resources: contextlib.AsyncExitStack = field(default_factory=contextlib.AsyncExitStack)
    transport: contextlib.AsyncExitStack = field(default_factory=contextlib.AsyncExitStack)
    client: EidosClient = field(init=False)
    tid: str | None = None
    initial_binding: ThreadBinding | None = None
    host: HostCallbacks | None = None
    tools: list[Payload] = field(default_factory=list)
    reusable: bool = False
    skill_rules: Payload = field(default_factory=dict)
    notifications: asyncio.Task[None] | None = None
    inventory: asyncio.Task[None] | None = None
    skills_refresh: asyncio.Task[None] | None = None
    skills_dirty: bool = False

    def refresh_servers(self, runtime: NativeRuntime, tid: str) -> None:
        """异步刷新已完成轮次的工具清单，旧线程或旧连接不得回写。"""
        menu = runtime.mcp_menu() if runtime.mcp_menu else None
        if menu is None or self.tid != tid or menu.connection_revision != self.settings["mcpRevision"]:
            return
        if self.inventory is not None:
            self.inventory.cancel()

        def current() -> bool:
            """分页期间连接、线程和菜单均须保持有效。"""
            return (
                self.inventory is asyncio.current_task() and self.tid == tid
                and runtime.mcp_menu is not None and runtime.mcp_menu() is menu
                and menu.connection_revision == self.settings["mcpRevision"]
            )

        self.inventory = asyncio.create_task(
            project_servers(self.client, tid, menu, current=current), name="mcp-inventory",
        )

    async def _refresh_skills(self, runtime: NativeRuntime, tid: str, cwd: str) -> None:
        """合并同时写入的技能变化，目录失效时保留上次可用快照。"""
        from protocol.eidos.client import EidosError

        while self.skills_dirty and runtime.on_skills is not None:
            self.skills_dirty = False
            try:
                async with asyncio.timeout(5):
                    catalog = await runtime.skill_catalog(self.client, cwd)
            except (EidosError, OSError, ValueError):
                if runtime.on_warning and self.skills_refresh is asyncio.current_task():
                    runtime.on_warning(cwd, "技能目录刷新失败，已保留上次结果。")
                continue
            if self.tid != tid or self.skills_refresh is not asyncio.current_task():
                return
            if not self.skills_dirty:
                selection = SkillSelection.parse(runtime.skill_settings() if runtime.skill_settings else None)
                runtime.on_skills(cwd, selection.selected(catalog))

    async def observe(self, runtime: NativeRuntime, tid: str) -> None:
        """独占连接级通知，轮次流和独立管理操作各自使用专用订阅。"""
        from protocol.eidos.client import EidosError
        from protocol.schema.eidos import (
            ConfigWarningNotification,
            GuardianWarningNotification,
            McpServerStatusUpdatedNotification,
            SkillsChangedNotification,
            WarningNotification,
        )

        warnings: set[str] = set()
        cwd = self.config.cwd or self.settings.get("cwd")
        if not isinstance(cwd, str) or not cwd:
            raise ValueError("内核连接缺少工作区")
        try:
            while True:
                event = (await self.client.next_notification()).payload
                if self.tid != tid or self.notifications is not asyncio.current_task():
                    return
                if isinstance(event, McpServerStatusUpdatedNotification) and runtime.mcp_menu:
                    menu = runtime.mcp_menu()
                    if menu is not None and runtime.mcp_revision() == self.settings["mcpRevision"]:
                        project_server_status(event, menu, tid)
                elif isinstance(event, SkillsChangedNotification) and runtime.on_skills:
                    self.skills_dirty = True
                    if self.skills_refresh is None or self.skills_refresh.done():
                        self.skills_refresh = asyncio.create_task(
                            self._refresh_skills(runtime, tid, cwd), name="skills-refresh",
                        )
                elif isinstance(event, ConfigWarningNotification) and runtime.on_warning:
                    # 配置错误的 details 可能包含原始配置行和凭据。
                    if event.summary not in warnings:
                        warnings.add(event.summary)
                        runtime.on_warning(cwd, event.summary)
                elif isinstance(event, (WarningNotification, GuardianWarningNotification)) and runtime.on_warning:
                    # 内核对宿主自动协商的单一开关也会给出整段配置提示。保留组合告警和用户配置错误。
                    if (
                        isinstance(event, WarningNotification)
                        and event.message.startswith("Under-development features enabled: default_mode_request_user_input. ")
                        and "features.default_mode_request_user_input=true" in self.config.config_overrides
                    ):
                        continue
                    if event.thread_id is None or event.thread_id == tid:
                        runtime.on_warning(cwd, event.message)
        except (EidosError, OSError):
            self.reusable = False

    async def open(self, home: Path) -> None:
        """先打开持久回执，再启动进程，退出时按相反顺序关闭。"""
        from protocol.eidos.client import (
            EidosClient,
            ReceiptStore,
        )

        store = self.resources.enter_context(ReceiptStore(str(home / "receipts.sqlite3")))
        await self.resources.enter_async_context(self.transport)
        self.client = await self.transport.enter_async_context(
            EidosClient(replace(self.config, receipts=store), handler=self.answer)
        )
        await self.client.initialize()

    def verify_permissions(self, response: ThreadResumeResponse | ThreadStartResponse, *, restoring: bool) -> None:
        """核对线程的权限边界，新建只读线程可在提交前显式调整网络策略。"""
        sandbox = response.sandbox.root
        if self.config.cloud:
            if sandbox.type not in {"readOnly", "workspaceWrite"}:
                raise RuntimeError("The Cloud server did not confirm a supported sandbox.")
            return
        expected = {
            "read-only": "readOnly", "workspace-write": "workspaceWrite", "danger-full-access": "dangerFullAccess",
        }
        if (response.approval_policy.model_dump(mode="json") != self.settings["approvalPolicy"]
                or response.approvals_reviewer.value != self.settings["approvalsReviewer"]
                or sandbox.type != expected.get(str(self.settings["sandbox"]))):
            raise RuntimeError("内核未确认当前审批或沙箱设置，已停止提交")
        if sandbox.type == "workspaceWrite" or (restoring and sandbox.type == "readOnly"):
            if sandbox.network_access != self.settings["network"]:
                raise RuntimeError("内核未确认工作区联网设置，已停止提交")

    async def reconnect(self, runtime: NativeRuntime, tid: str, turn_id: str) -> None:
        """只重连原端点和原线程，先订阅再读取历史，不重新提交用户输入。"""
        from protocol.eidos.client import EidosClient

        host = self.host
        if not self.config.server_url or not host or self.tid != tid or host.active_turn != (tid, turn_id):
            raise RuntimeError("无法确认待恢复的活动轮次")
        if self.notifications is not None:
            self.notifications.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.notifications
        config = replace(self.config, receipts=self.client.receipts)
        async with asyncio.timeout(12):
            # 一轮可跨多次连接续期，仅保留当前连接及同一回执库。
            await self.transport.aclose()
            fresh = await self.transport.enter_async_context(EidosClient(config, handler=self.answer))
            await fresh.initialize()
            fresh.register_turn_notifications(tid, turn_id)
            response = await fresh.thread_resume(tid, {"excludeTurns": True})
            self.verify_permissions(response, restoring=True)
            if response.thread.id != tid or self.host is not host or host.active_turn != (tid, turn_id):
                fresh.unregister_turn_notifications(turn_id)
                raise RuntimeError("内核未确认原线程或审批配置")
            self.client = fresh
            self.notifications = asyncio.create_task(self.observe(runtime, tid))

    async def answer(self, method: str, params: Payload | None) -> Payload | ServerReply:
        """只把当前线程和轮次的双向请求交给对应前端。"""
        host = self.host
        if host is None or params is None or host.active_turn is None:
            raise RuntimeError("内核请求不属于当前活动轮次")
        active = host.active_turn
        handler = host
        child, turn = params.get("threadId"), params.get("turnId")
        if active != (child, turn):
            if (not isinstance(child, str) or not child or child == active[0] or not isinstance(turn, str)
                    or not turn or method not in {
                        "item/commandExecution/requestApproval", "item/fileChange/requestApproval",
                        "item/permissions/requestApproval", "mcpServer/elicitation/request",
                    }):
                raise RuntimeError("内核请求不属于当前活动轮次")
            if method == "mcpServer/elicitation/request":
                meta = params.get("_meta")
                if not isinstance(meta, dict) or meta.get("agent_runtime_approval_kind") != "mcp_tool_call":
                    raise RuntimeError("不允许跨线程表单")
            handler = await self.child_handler(host, active, child, turn, method, params)
        result = await handler.answer(method, params)
        if self.host is not host or host.active_turn != active:
            raise RuntimeError("请求所属轮次已结束")
        return result

    async def child_handler(
        self, host: HostCallbacks, active: tuple[str, str], child: str, turn: str, method: str, params: Payload,
    ) -> HostCallbacks:
        """只接纳内核确认的直属子线程当前轮次，补丁预览使用同轮同条目的快照。"""
        from protocol.schema.eidos import FileChangeThreadItem

        patch = method == "item/fileChange/requestApproval"
        async with asyncio.timeout(5):
            thread = (await self.client.thread_read(child, include_turns=False)).thread
            if thread.id != child or thread.parent_thread_id != active[0]:
                raise RuntimeError("内核请求不属于当前活动轮次")
            latest = await anext(recent_turns(self.client, child, limit=1, full=patch), None)
        if (latest is None or latest.id != turn or latest.status.value != "inProgress"
                or self.host is not host or host.active_turn != active):
            raise RuntimeError("请求所属轮次已结束")
        handler = replace(host)
        handler.active_turn = (child, turn)
        handler.source = {"agent_id": child, "agent_type": thread.agent_nickname or thread.agent_role or "agent"}
        if patch:
            for item in latest.items:
                if isinstance(item.root, FileChangeThreadItem) and item.root.id == params.get("itemId"):
                    await handler.file_change(child, turn, item.root, completed=False)
                    break
            else:
                raise RuntimeError("子线程缺少待审补丁")
        return handler

    async def close(self) -> None:
        """解除回调并等待进程和回执库关闭。"""
        self.host = None
        tasks = [task for task in (self.notifications, self.inventory, self.skills_refresh) if task is not None]
        self.notifications = self.inventory = self.skills_refresh = None
        for task in tasks:
            task.cancel()
        try:
            await self.resources.aclose()
        finally:
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task


def _settings_delta(previous: EidosConfig, current: EidosConfig) -> Payload | None:
    """仅允许在凭据、模型能力、工作区和其余进程参数不变时热切换模型及推理强度。"""
    if previous == current:
        return {}
    if replace(previous, config_overrides=current.config_overrides) != current:
        return None
    keys = {"model": "model", "model_reasoning_effort": "effort"}
    before = tomllib.loads("\n".join(previous.config_overrides))
    after = tomllib.loads("\n".join(current.config_overrides))
    delta: Payload = {}
    for key in before.keys() | after.keys():
        if before.get(key) == after.get(key):
            continue
        value = after.get(key)
        if key not in keys or not isinstance(value, str):
            return None
        delta[keys[key]] = value
    return delta


async def resume_thread(
    client: EidosClient, tid: str, config: EidosConfig,
    params: Payload, extensions: Payload,
) -> ThreadResumeResponse:
    """恢复时只请求线程元数据，按当前模型配置覆盖并核对内核持久设置。"""
    if config.cloud:
        thread = await client.thread_resume(tid, {"excludeTurns": True})
        if thread.thread.id != tid:
            raise RuntimeError("Cloud resumed a different thread.")
        return thread
    overrides = dict(extensions)
    options: Payload = {**params, "excludeTurns": True, "config": overrides}
    configured = tomllib.loads("\n".join(config.config_overrides))
    model = configured.get("model")
    provider = configured.get("model_provider")
    effort = configured.get("model_reasoning_effort")
    if isinstance(model, str):
        options["model"] = model
    if isinstance(provider, str):
        options["modelProvider"] = provider
    if isinstance(effort, str):
        overrides["model_reasoning_effort"] = effort
    thread = await client.thread_resume(tid, options)
    if thread.thread.id != tid:
        raise RuntimeError("内核恢复了不同的会话")
    if (
        (isinstance(model, str) and thread.model != model)
        or (isinstance(provider, str) and thread.model_provider != provider)
        or (isinstance(effort, str) and (
            thread.reasoning_effort is None or thread.reasoning_effort.root != effort
        ))
    ):
        raise RuntimeError("内核未确认当前模型或推理强度，已停止提交")
    return thread


@contextlib.asynccontextmanager
async def connect_thread(
    runtime: NativeRuntime, sessions: NativeSessions | None, host: HostCallbacks,
    config: EidosConfig, params: Payload, extensions: Payload,
    history: ConversationHistoryPort, *, review: bool,
) -> typing.AsyncIterator[NativeConnection]:
    """在会话范围借用独占连接，配置变更或异常退出时释放进程。"""
    from protocol.eidos.client import EidosError

    ctx = host.context
    # 完全访问模式只向明确支持表单的用户根线程转发非空输入请求。
    if (
        config.server_url is None and not review and host.elicitation is not None and not host.source
        and (config.tool_capabilities or {}).get("userInput") is True
        and ctx.source == "tui" and ctx.agent.depth == 0
    ):
        config = replace(config, standard_form_input=True)
    binding = ThreadBinding(runtime.home, runtime.thread_scope(ctx.cwd), ctx.cid, ctx.sid)
    tid = binding.resolve()
    scope = (ctx.cid, ctx.sid)
    previous = sessions.connections.get(scope) if sessions else None
    if previous is not None and previous.host is not None:
        raise RuntimeError("当前会话仍有活动轮次")
    path = runtime.home / "config.toml"
    permissions = ctx.permissions
    network = permissions.network_access == "enabled"
    settings: Payload = {"cwd": ctx.cwd} if config.cloud else {
        **params, "extensions": extensions,
        "network": network,
        "mcpRevision": None if review else runtime.mcp_revision(),
        "skills": runtime.skill_settings() if runtime.skill_settings else None,
        "skillRoots": [str(root) for root in runtime.skill_roots()],
        "configTime": path.stat().st_mtime_ns if path.is_file() else None,
    }
    specs = [] if config.cloud else list(host.tools.values())
    connection = previous or NativeConnection(config, settings)
    connection.reusable = False
    connection.host = host
    try:
        if previous is not None and tid and not review and (
            previous.tid == tid and previous.settings == settings
            and previous.notifications is not None and not previous.notifications.done()
            and (delta := _settings_delta(previous.config, config)) is not None
        ):
            try:
                # 仅在提交之前恢复退出的进程，不能重试实际任务。
                async with asyncio.timeout(3):
                    if delta:
                        await connection.client.update_settings(tid, delta)
                    current = await connection.client.thread_read(tid, include_turns=False)
                if current.thread.id != tid:
                    raise RuntimeError("内核返回了不同的会话")
                effort = current.thread.reasoning_effort
                if (
                    ("model" in delta and current.thread.model != delta["model"])
                    or ("effort" in delta and (effort is None or effort.root != delta["effort"]))
                    or await runtime.current_skill_rules(connection.client, ctx.cwd) != previous.skill_rules
                ):
                    connection = NativeConnection(config, settings, host=host)
                else:
                    connection.config = config
            except (EidosError, OSError, TimeoutError):
                connection = NativeConnection(config, settings, host=host)
        elif previous is not None:
            connection = NativeConnection(config, settings, host=host)
        if connection is not previous:
            # 关闭旧进程前先占用会话，避免另一轮在等待期间借到正在退出的连接。
            if sessions is not None:
                if sessions.connections.get(scope) is not previous:
                    raise RuntimeError("内核会话已关闭")
                sessions.connections[scope] = connection
            if previous is not None:
                await previous.close()
            if connection.host is not host:
                raise RuntimeError("内核会话已关闭")
            await connection.open(runtime.home)
            client = connection.client
            connection.skill_rules = await runtime.skills_config(client, ctx.cwd)
            overrides: Payload = {**extensions, **connection.skill_rules}
            if not config.cloud and permissions.sandbox_mode == "workspace-write":
                overrides["sandbox_workspace_write.network_access"] = network
            if not config.cloud and not review:
                instructions = runtime.conversation_instructions()
                extra = params.get("developerInstructions")
                if isinstance(extra, str) and extra:
                    instructions += "\n" + extra
                params = {**params, "developerInstructions": instructions}
            creating = tid is None
            if tid:
                thread = await resume_thread(client, tid, config, params, overrides)
            else:
                start: Payload = {} if config.cloud else {**params, "config": overrides, "dynamicTools": specs}
                if config.standard_form_input and not config.cloud:
                    start["threadSource"] = "user"
                thread = await client.thread_start(start)
                tid = thread.thread.id
            sandbox = thread.sandbox.root
            connection.verify_permissions(thread, restoring=False)
            if not config.cloud and sandbox.type == "readOnly" and sandbox.network_access != network:
                await client.update_settings(tid, {"sandboxPolicy": {"type": "readOnly", "networkAccess": network}})
            if not creating and not config.cloud:
                await client.replace_tools(tid, specs)
            if creating:
                messages = [] if config.cloud else [
                    {"role": str(entry.actor), "content": str(entry.payload["content"])}
                    for entry in _history_messages(history, ctx.sid)
                    if entry.turn_id != ctx.turn_id and entry.payload.get("content")
                ]
                if messages:
                    await client.import_history(tid, messages)
                binding.resolve(tid)
                if not messages:
                    connection.initial_binding = binding
            connection.tid = tid
            connection.notifications = asyncio.create_task(connection.observe(runtime, tid))
        elif tid and not config.cloud and connection.tools != specs:
            await connection.client.replace_tools(tid, specs)
        if connection.host is not host:
            raise RuntimeError("内核会话已关闭")
        connection.tools = specs
        yield connection
    finally:
        connection.initial_binding = None
        connection.host = None
        if not connection.reusable or review or sessions is None or sessions.connections.get(scope) is not connection:
            if sessions is not None and sessions.connections.get(scope) is connection:
                del sessions.connections[scope]
            await connection.close()


@dataclass(slots=True)
class NativeSessions:
    """持有本地会话的分支和删除操作，内核线程仅按已保存的关联定位。"""

    runtime: NativeRuntime
    history: ConversationHistoryPort
    workspace: typing.Callable[[], str]
    writer: TranscriptFactory
    path: typing.Callable[[str], str]
    active_threads: dict[str, tuple[str, EidosClient]] = field(default_factory=dict)
    controls: dict[tuple[str, str, str], typing.Callable[[SteerTurnInput], typing.Awaitable[bool | None]]] = field(default_factory=dict)

    connections: dict[tuple[str, str], NativeConnection] = field(default_factory=dict, repr=False)

    @property
    def remote(self) -> bool:
        """当前会话端口是否指向远端内核。"""
        return bool(self.runtime.server_url)

    def rebind(
        self, runtime: NativeRuntime, history: ConversationHistoryPort, writer: TranscriptFactory,
        path: typing.Callable[[str], str],
    ) -> None:
        """旧连接释放后原地切换所有会话依赖，避免其他端口仍指向旧环境。"""
        if self.connections or self.active_threads or self.controls:
            raise RuntimeError("Finish the active turn and close its connection before switching environments.")
        self.runtime, self.history, self.writer, self.path = runtime, history, writer, path

    async def close_session(self, cid: str, sid: str) -> None:
        """在会话退出、手动维护或切换执行边界时释放本地进程。"""
        connection = self.connections.pop((cid, sid), None)
        if connection is not None:
            await connection.close()

    async def close(self) -> None:
        """在宿主退出时关闭所有尚未结束的内核会话。"""
        async with contextlib.AsyncExitStack() as cleanup:
            for connection in self.connections.values():
                cleanup.push_async_callback(connection.close)
            self.connections.clear()

    async def steer(self, cid: str, sid: str, turn_id: str, value: SteerTurnInput) -> bool | None:
        """将文本和附件原样交给活动轮次，无法映射的额外上下文留给下一轮。"""
        submit = self.controls.get((cid, sid, turn_id))
        if submit is None or value.extras:
            return False
        return await submit(value)

    def _local_turn(self, coordinates: TurnCoordinates) -> tuple[ConfirmedTurn | None, set[str]]:
        """只认可目标会话和轮次的终态与已写入的答复标识。"""
        items: set[str] = set()
        for entry in reversed(self.history.read_transcript(coordinates.sid)):
            if entry.session_id != coordinates.sid or entry.turn_id != coordinates.turn_id:
                continue
            if entry.event == "turn.completed":
                return ConfirmedTurn(coordinates, "completed"), items
            if entry.event == "turn.interrupted":
                return ConfirmedTurn(coordinates, "interrupted"), items
            if entry.event == "turn.failed":
                return ConfirmedTurn(coordinates, "failed"), items
            if entry.event == "message.created" and entry.actor == "assistant":
                item_id = entry.payload.get("item_id")
                if isinstance(item_id, str):
                    items.add(item_id)
        return None, items

    def _has_input_marker(self, coordinates: TurnCoordinates) -> bool:
        """只有带有本次提交标记的普通输入才能按消息标识恢复。"""
        markers = [
            entry.payload.get("client_message_id") for entry in self.history.read_transcript(coordinates.sid)
            if entry.session_id == coordinates.sid and entry.turn_id == coordinates.turn_id
            and entry.event == "turn.started" and entry.actor == "system"
        ]
        return markers == [coordinates.turn_id]

    async def reconcile_turn(self, coordinates: TurnCoordinates) -> ConfirmedTurn | None:
        """先查本地终态，断线时据内核回执补齐遗漏的终答和终态，最后才能解除门禁。"""
        confirmed, _ = self._local_turn(coordinates)
        if confirmed is not None:
            return confirmed
        if not (self.runtime.home / "threads.sqlite3").is_file():
            return None
        from protocol.eidos.client import (
            EidosError,
            EidosClient,
            ReceiptStore,
        )
        cwd = self.runtime.thread_scope(self.workspace())
        sid, turn_id = coordinates.sid, coordinates.turn_id
        tid = ThreadBinding(self.runtime.home, cwd, coordinates.cid, sid).resolve()
        if tid is None:
            return None
        receipts = str(self.runtime.home / "receipts.sqlite3")
        with ReceiptStore(receipts) as store:
            receipt = store.turn(tid, turn_id)
            if receipt is None:
                return None
            recover_input = receipt.turn_id is None
            if recover_input and (receipt.state != "unknown" or not self._has_input_marker(coordinates)):
                return None
            config = await self.runtime.configure(cwd, {}, store, operation="management")
            try:
                async with EidosClient(config) as client:
                    await client.initialize()
                    turn = await recorded_turn(
                        client, store, tid, turn_id, client_message_id=turn_id if recover_input else None,
                    )
            except (EidosError, OSError, ValueError):
                return None
        if turn is None or not turn.id or turn.status.value not in {"completed", "failed", "interrupted"}:
            return None
        if not recover_input and turn.id != receipt.turn_id:
            return None
        # 仅在本地补写期间串行化跨进程对账，不持锁等待内核。
        with contextlib.closing(sqlite3.connect(self.runtime.home / "threads.sqlite3")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(
                "SELECT 1 FROM threads WHERE cwd=? AND cid=? AND sid=? AND tid=?",
                (cwd, coordinates.cid, sid, tid),
            ).fetchone():
                return None
            confirmed, items = self._local_turn(coordinates)
            if confirmed is not None:
                return confirmed
            if recover_input:
                # 协议客户端的原始回执可能迟到，不用无条件写入覆盖它。
                with ReceiptStore(receipts) as current:
                    if current.turn(tid, turn_id) != receipt or not self._has_input_marker(coordinates):
                        return None
            reply = final_reply_item(turn) if turn.status.value == "completed" else None
            text = ""
            sink = self.writer(self.path(sid), session_id=sid, turn_id=turn_id)
            sink.open()
            try:
                if reply and reply[1] and reply[0] not in items:
                    item_id, text = reply
                    sink.append("message.created", actor="assistant", payload={
                        "content": text, "item_id": item_id, "phase": "final_answer",
                    })
                    # 记录器在磁盘不可写时可能只上报告警，读回成功后才能写终态。
                    if item_id not in self._local_turn(coordinates)[1]:
                        return None
                record_turn_finished(
                    sink, status=turn.status.value, error=turn.error.message if turn.error else None,
                    terminal_meta={"kernel_thread_id": tid, "kernel_turn_id": turn.id} if recover_input else None,
                )
            finally:
                sink.close()
            confirmed, _ = self._local_turn(coordinates)
            return replace(confirmed, recovered_reply=text) if confirmed else None

    def _recovered_boundary(self, tid: str, turn_id: str) -> str | None:
        """从原线程唯一绑定的会话中读取已确认的物理轮次，分支副本不能充当原件。"""
        with contextlib.closing(sqlite3.connect(self.runtime.home / "threads.sqlite3")) as db:
            rows = db.execute(
                "SELECT cid,sid FROM threads WHERE cwd=? AND tid=?", (self.runtime.thread_scope(self.workspace()), tid),
            ).fetchall()
        if len(rows) != 1:
            return None
        cid, sid = rows[0]
        if not self._has_input_marker(TurnCoordinates(cid, sid, turn_id)):
            return None
        matches = [
            entry.payload.get("kernel_turn_id") for entry in self.history.read_transcript(sid)
            if entry.session_id == sid and entry.turn_id == turn_id and entry.actor == "system"
            and entry.event in {"turn.completed", "turn.interrupted", "turn.failed"}
            and entry.payload.get("kernel_thread_id") == tid
        ]
        if len(matches) == 1 and isinstance(matches[0], str) and matches[0].strip():
            return matches[0]
        return None

    def _boundary(self, store: ReceiptStore, tid: str, turn_id: str) -> str:
        """沿分支来源查找原始轮次回执，不能把宿主消息标识当作内核轮次标识。"""
        visited = set()
        with contextlib.closing(sqlite3.connect(self.runtime.home / "forks.sqlite3")) as db:
            while tid not in visited:
                visited.add(tid)
                receipt = store.turn(tid, turn_id)
                if receipt and receipt.turn_id:
                    return receipt.turn_id
                if receipt is not None:
                    if receipt.state == "unknown" and (physical := self._recovered_boundary(tid, turn_id)):
                        return physical
                    break
                row = db.execute("SELECT parent FROM lineage WHERE child=?", (tid,)).fetchone()
                if not row:
                    break
                tid = row[0]
        raise ValueError("分支边界缺少已确认的内核轮次")

    async def _fork_thread(
        self, cwd: str, tid: str, before: str | None, reserve: typing.Callable[[], None],
    ) -> str:
        """仅让内核复制线程上下文和工具调用，不在分支时触发推理。"""
        from protocol.eidos.client import (
            EidosError,
            EidosClient,
            ReceiptStore,
        )

        preferences = self.runtime.active_preferences
        with ReceiptStore(str(self.runtime.home / "receipts.sqlite3")) as store:
            config = await self.runtime.configure(cwd, preferences() if preferences else {}, store, operation="fork")
            params: dict[str, ThawedJsonValue] = {"excludeTurns": True} if config.cloud else {
                "cwd": cwd, "sandbox": "read-only", "approvalPolicy": "never", "excludeTurns": True,
            }
            extensions = self.runtime.extensions(cwd)
            if extensions:
                params["config"] = extensions
                config = with_mcp_environment(config, extensions)
            if before:
                params["beforeTurnId"] = self._boundary(store, tid, before)
            try:
                async with EidosClient(config) as client:
                    await client.initialize()
                    reserve()
                    return (await client.thread_fork(tid, params)).thread.id
            except EidosError as error:
                raise RuntimeError(f"内核分支未确认 · {error}") from error

    async def fork_session(
        self, *, cid: str, sid: str, request_id: str,
        prompt_source: typing.Literal["none", "server", "client"], before_turn_id: str | None = None,
    ) -> ConversationForkReceipt:
        """复制展示消息，已有线程的执行历史交给内核分支，未确认的请求禁止重放。"""
        prompt = None
        copied = []
        for entry in _history_messages(self.history, sid):
            if before_turn_id and entry.turn_id == before_turn_id:
                if entry.actor == "user":
                    prompt = ForkPrompt(
                        str(entry.payload.get("content") or ""),
                        tuple(entry.payload.get("attachments") or ()), entry.payload.get("extras") or {},
                    )
                break
            copied.append(entry)
        if before_turn_id and prompt is None:
            raise ValueError("无法在本地历史中定位分支边界")
        self.runtime.home.mkdir(parents=True, exist_ok=True)
        key = (cid, sid, before_turn_id, prompt_source)
        cwd = self.runtime.thread_scope(self.workspace())
        source = ThreadBinding(self.runtime.home, cwd, cid, sid).resolve()
        with contextlib.closing(sqlite3.connect(self.runtime.home / "forks.sqlite3")) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS forks (
                request_id TEXT PRIMARY KEY, cid TEXT, sid TEXT, boundary TEXT, source TEXT,
                target TEXT, session TEXT, items INTEGER, turns INTEGER
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS lineage (child TEXT PRIMARY KEY, parent TEXT NOT NULL, sid TEXT)")
            row = db.execute(
                "SELECT cid,sid,boundary,source,target,session,items,turns FROM forks WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if row:
                if row[:4] != key:
                    raise ValueError("分支请求与已保存的会话或边界不一致")
                target, session, items, turns = row[4:]
                if items is None:
                    raise RuntimeError("上次分支尚未确认，已阻止重复创建")
            else:
                target = new_cid()
                session = new_sid(target)

                def reserve() -> None:
                    """在第一次可能产生副作用前抢占请求，准备阶段失败仍允许重试。"""
                    inserted = db.execute(
                        "INSERT INTO forks VALUES (?,?,?,?,?,?,?,NULL,NULL) ON CONFLICT(request_id) DO NOTHING",
                        (request_id, *key, target, session),
                    )
                    if inserted.rowcount != 1:
                        raise RuntimeError("分支请求已被占用，已阻止重复创建")
                    db.commit()

                if source:
                    child = await self._fork_thread(cwd, source, before_turn_id, reserve)
                    ThreadBinding(self.runtime.home, cwd, target, session).resolve(child)
                    db.execute("INSERT INTO lineage VALUES (?,?,?)", (child, source, session))
                else:
                    reserve()
                path = self.path(session)
                for entry in copied:
                    sink = self.writer(path, session_id=session, turn_id=entry.turn_id)
                    sink.open()
                    try:
                        sink.append(entry.event, actor=entry.actor, payload=dict(entry.payload))
                    finally:
                        sink.close()
                items = len(copied)
                turns = len({entry.turn_id for entry in copied})
                db.execute(
                    "UPDATE forks SET items=?,turns=? WHERE request_id=?",
                    (items, turns, request_id),
                )
        return ConversationForkReceipt(
            request_id, cid, sid, prompt_source, target, session, items,
            turns, before_turn_id, prompt if prompt_source == "server" else None,
        )

    async def delete(self, request: ThreadDeletionRequest) -> ThreadDeletionReceipt:
        """先请求内核删除对应线程，确认后再允许清理本地索引。"""
        path = self.runtime.home / "threads.sqlite3"
        if path.exists():
            try:
                with contextlib.closing(sqlite3.connect(path)) as db:
                    for target in request.targets:
                        await self.close_session(target.cid, target.sid)
                        rows = db.execute(
                            "SELECT tid FROM threads WHERE cid=? AND sid=?", (target.cid, target.sid),
                        ).fetchall()
                        for (tid,) in rows:
                            await self._delete_thread(tid)
                            with db:
                                db.execute(
                                    "DELETE FROM threads WHERE cid=? AND sid=? AND tid=?",
                                    (target.cid, target.sid, tid),
                                )
            except (ImportError, sqlite3.Error, OSError, ValueError) as exc:
                raise ThreadDeletionError(outcome="unknown", code="local_delete_failed") from exc
        return self._finish_deletion(request)

    def _finish_deletion(self, request: ThreadDeletionRequest) -> ThreadDeletionReceipt:
        """清理分支记录后确认删除，允许中断后继续完成。"""
        forks = self.runtime.home / "forks.sqlite3"
        if forks.exists():
            try:
                with contextlib.closing(sqlite3.connect(forks)) as db, db:
                    db.execute("CREATE TABLE IF NOT EXISTS lineage (child TEXT PRIMARY KEY, parent TEXT NOT NULL, sid TEXT)")
                    for target in request.targets:
                        db.execute("UPDATE lineage SET sid=NULL WHERE sid=?", (target.sid,))
                        db.execute(
                            "DELETE FROM forks WHERE (cid=? AND sid=?) OR (target=? AND session=?)",
                            (target.cid, target.sid, target.cid, target.sid),
                        )
                    # 保留存活分支仍需追溯的祖先，仅清理不可达的中间映射。
                    db.execute("""
                        WITH RECURSIVE live(tid) AS (
                            SELECT child FROM lineage WHERE sid IS NOT NULL
                            UNION SELECT parent FROM lineage JOIN live ON child=live.tid
                        )
                        DELETE FROM lineage WHERE child NOT IN (SELECT tid FROM live)
                    """)
            except sqlite3.Error as exc:
                raise ThreadDeletionError(outcome="unknown", code="fork_cleanup_failed") from exc
        return ThreadDeletionReceipt(request.request_id, request.root, request.targets)

    async def _delete_thread(self, tid: str) -> None:
        """向本地进程提交已知线程标识，无需配置模型。"""
        from protocol.eidos.client import (
            EidosError,
            EidosClient,
            ReceiptStore,
        )
        from protocol.schema.eidos import ThreadDeleteResponse

        with ReceiptStore() as store:
            config = await self.runtime.configure(self.workspace(), {}, store, operation="management")
            try:
                async with EidosClient(config) as client:
                    await client.initialize()
                    await client.request("thread/delete", {"threadId": tid}, response_model=ThreadDeleteResponse)
            except EidosError as exc:
                raise ThreadDeletionError(outcome="unknown", code="thread_delete_failed") from exc

    async def recover(self, request: ThreadDeletionRequest) -> ThreadDeletionReceipt:
        """仅当原计划的全部线程关联均已清除时确认删除。"""
        path = self.runtime.home / "threads.sqlite3"
        if path.exists():
            try:
                with contextlib.closing(sqlite3.connect(path)) as db:
                    for target in request.targets:
                        row = db.execute(
                            "SELECT 1 FROM threads WHERE cid=? AND sid=?", (target.cid, target.sid),
                        ).fetchone()
                        if row:
                            raise ThreadDeletionError(outcome="unknown", code="local_delete_pending")
            except sqlite3.Error as exc:
                raise ThreadDeletionError(outcome="unknown", code="thread_lookup_failed") from exc
        return self._finish_deletion(request)


if __name__ == '__main__':
    pass
