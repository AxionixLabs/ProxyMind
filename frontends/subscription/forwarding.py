# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import functools
import math
import time
import typing
from collections.abc import (
    Callable,
    Mapping,
)

from agent.adapters.turns.root import RootTurnCommandExecutor
from agent.application.turns.commands import (
    SubmitTurnResult,
    TurnApplication,
)
from agent.application.turns.run_result import RunResult
from agent.ports import SubscriptionHost
from agent.protocol import (
    SubmitTurnCommand,
    TurnCoordinates,
)
from infrastructure.errors import AppError
from observability import observe
from protocol.schema.json_value import JsonValue
from .client import AgentClient
from .models import (
    AgentInboxItem,
    AgentForwardRequest,
    AgentLiveStatus,
    AgentSessionRuntime
)
from .status import AgentStatusOutbox


class RootTurnRunner(typing.Protocol):
    """定义组合根提供的根轮次执行能力。"""

    async def __call__(
        self,
        host: SubscriptionHost,
        pref_config: dict[str, typing.Any] | None = None,
        *,
        message: str,
        **kwargs: typing.Any,
    ) -> RunResult:
        """执行一次已冻结的根轮次。"""
        ...


EnvironmentSnapshotProvider = Callable[
    [SubscriptionHost],
    dict[str, typing.Any] | None,
]


def capture_active_turn_environment(
    _host: SubscriptionHost,
) -> dict[str, typing.Any] | None:
    """在缺少组合根环境能力时返回明确配置错误。"""
    raise RuntimeError("subscription environment snapshot provider is required")


async def run_root_turn(
    _host: SubscriptionHost,
    _pref_config: dict[str, typing.Any] | None = None,
    *,
    message: str,
    **_kwargs: typing.Any,
) -> RunResult:
    """在缺少组合根根轮次能力时返回明确配置错误。"""
    _ = message
    raise RuntimeError("subscription root turn runner is required")


class AgentForwardHandler(typing.Protocol):
    """处理一条服务端 forward 请求。"""

    async def handle_control(self, message: dict[str, JsonValue]) -> None:
        """处理绑定当前订阅任务的控制请求。"""
        ...

    async def handle(
        self,
        host: SubscriptionHost,
        client: AgentClient,
        connection: typing.Any,
        runtime: AgentSessionRuntime,
        request: AgentForwardRequest,
        live_status: AgentLiveStatus
    ) -> None:
        """处理一条服务端 forward 请求。"""
        ...


def normalize_forward_request(
    payload: dict[str, typing.Any]
) -> str:
    """解析 `task.dispatch` 载荷中的执行参数。"""
    message = payload.get("message")
    if not isinstance(message, str):
        raise ValueError("task.dispatch payload.message must be a string")
    attachments = payload.get("attachments", [])
    if not isinstance(attachments, list) or len(attachments) > 8:
        raise ValueError("task.dispatch attachments must contain at most eight items")
    for item in attachments:
        if not isinstance(item, dict) or item.get("kind") not in {"image", "file"}:
            raise ValueError("task.dispatch attachment is invalid")
        data = item.get("data_url")
        text = item.get("text")
        if not (
            isinstance(data, str) and data.startswith("data:") and ";base64," in data
            or item["kind"] == "file" and isinstance(text, str) and text
        ):
            raise ValueError("task.dispatch attachment content is required")
    if not message.strip() and not attachments:
        raise ValueError("task.dispatch payload.message must be non-empty")

    metadata_raw = payload.get("metadata")
    if metadata_raw is not None and not isinstance(metadata_raw, dict):
        raise ValueError("task.dispatch payload.metadata must be an object")

    return message


def resolve_forward_timeout_sec(payload: dict[str, typing.Any]) -> float | None:
    """解析 `task.dispatch` 的超时设置。"""
    if (raw := payload.get("timeout_sec")) in (None, ""):
        return None

    try:
        timeout_sec = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("task.dispatch payload.timeout_sec must be numeric") from exc

    if not math.isfinite(timeout_sec) or timeout_sec <= 0:
        raise ValueError("task.dispatch payload.timeout_sec must be greater than 0")

    return timeout_sec


def get_runtime_message_cache(runtime: AgentSessionRuntime) -> set[str]:
    """返回订阅运行态中的转发消息去重集合。"""
    if runtime.forwarded_message_ids is None:
        runtime.forwarded_message_ids = set()
    return runtime.forwarded_message_ids


class AgentExecutor(object):
    """执行服务端下发的本地任务并回写结果。"""

    def __init__(
        self,
        turn_runner: RootTurnRunner | None = None,
        *,
        turn_application: TurnApplication[RunResult] | None = None,
        environment_snapshot_provider: EnvironmentSnapshotProvider | None = None,
    ) -> None:
        """绑定组合根提供的根轮次和环境能力。"""
        self._turn_runner = turn_runner or run_root_turn
        self._environment_snapshot_provider = (
            environment_snapshot_provider or capture_active_turn_environment
        )
        self._turn_application = turn_application

    async def close(self) -> None:
        """关闭由订阅执行器持有的长生命周期 Turn application。"""
        if self._turn_application is not None:
            await self._turn_application.close(cancel_running=True)

    async def execute(
        self,
        host: SubscriptionHost,
        client: AgentClient,
        connection: typing.Any,
        runtime: AgentSessionRuntime,
        request: AgentForwardRequest,
        live_status: AgentLiveStatus | None = None,
        *,
        turn_id: str | None = None,
        status_outbox: AgentStatusOutbox | None = None
    ) -> None:
        """执行一条服务端下发的本地任务。"""
        try:
            message = normalize_forward_request(request.payload)
            timeout_sec = resolve_forward_timeout_sec(request.payload)
        except ValueError as error:
            if status_outbox is not None:
                await status_outbox.failed(request, session_id=runtime.session_id, error=error)
            raise
        metadata_raw = request.payload.get("metadata")
        forward_metadata = metadata_raw if isinstance(metadata_raw, dict) else {}

        metadata = dict(forward_metadata)
        metadata["cid"] = request.cid
        metadata["sid"] = request.sid

        started_at = time.perf_counter()

        observe(
            "agent.forward.start",
            call_id=request.call_id,
            message_id=request.message_id,
            message_chars=len(message),
            timeout_sec=timeout_sec or 0,
            metadata_fields=len(forward_metadata),
        )
        if live_status is not None:
            live_status.update(
                "Server Task Received", request.call_id
            )

        try:
            session_mode = request.payload["session_mode"]
            if session_mode == "existing":
                await host.conversation.bind(request.cid, request.sid, source="web")
            elif session_mode != "create":
                raise ValueError("task.dispatch session_mode must be create or existing")
            turn_id = request.payload["turn_id"]
            if not isinstance(turn_id, str) or not turn_id.strip():
                raise ValueError("task.dispatch turn_id is required")
            operation = functools.partial(self._turn_runner, host, source="web")
            if status_outbox is not None:
                progress = await status_outbox.started(request, session_id=runtime.session_id)
                operation = functools.partial(
                    operation, on_turn_progress=progress, on_turn_input_event=progress.observe_input,
                )
            else:
                await client.send_task_started(
                    connection, session_id=runtime.session_id, cid=request.cid, sid=request.sid,
                    call_id=request.call_id,
                )

            environment_snapshot = self._environment_snapshot_provider(host)
            command = self._build_command(
                request,
                message=message,
                metadata=metadata,
                timeout_sec=timeout_sec,
                turn_id=turn_id,
                session_mode=session_mode,
                environment_snapshot=environment_snapshot,
            )

            execute_root_turn = RootTurnCommandExecutor(operation)

            execution: SubmitTurnResult[RunResult]
            if self._turn_application is None:
                raise RuntimeError("turn application is required")
            submitted = self._turn_application.submit(
                command,
                execute_root_turn,
            )

            if timeout_sec is not None:
                execution = await asyncio.wait_for(
                    submitted,
                    timeout=timeout_sec,
                )
            else:
                execution = await submitted

            result = execution.value
            projected_status = execution.projection.status

            if projected_status == "interrupted":
                await self._send_cancelled(
                    client,
                    connection,
                    runtime,
                    request,
                    status_outbox=status_outbox,
                    reason="user_interrupted",
                )
                return None

            if projected_status != "completed":
                raise AppError(result.error or f"run {projected_status}")

            if len(result.assistant_text.encode("utf-8")) > 4 * 1024 * 1024:
                raise AppError("本地任务已完成，回答超过同步上限，请在本机查看完整内容")
            if status_outbox is not None:
                await status_outbox.completed(request, session_id=runtime.session_id, result=result.assistant_text)
            else:
                await client.send_task_completed(
                    connection,
                    session_id=runtime.session_id,
                    cid=request.cid,
                    sid=request.sid,
                    call_id=request.call_id,
                    result=result.assistant_text,
                )
        except Exception as error:
            if status_outbox is not None:
                await status_outbox.failed(
                    request,
                    session_id=runtime.session_id,
                    error=error,
                )
            else:
                await client.send_task_failed(
                    connection,
                    session_id=runtime.session_id,
                    cid=request.cid,
                    sid=request.sid,
                    call_id=request.call_id,
                    error_type=type(error).__name__,
                    error_message=str(error),
                )
            raise

        observe(
            "agent.forward.complete",
            call_id=request.call_id,
            elapsed_ms=int((time.perf_counter() - started_at) * 1000),
        )

    @staticmethod
    def _build_command(
        request: AgentForwardRequest,
        *,
        message: str,
        metadata: Mapping[str, typing.Any],
        timeout_sec: float | None,
        turn_id: str | None,
        session_mode: typing.Literal["create", "existing"],
        environment_snapshot: Mapping[str, typing.Any] | None,
    ) -> SubmitTurnCommand:
        """把订阅请求冻结为可恢复的主动 Turn 命令。"""
        command_extras: dict[str, typing.Any] = {
            "cid": request.cid,
            "sid": request.sid,
            "call_id": request.call_id,
            "message_id": request.message_id,
            "session_mode": session_mode,
            "metadata": dict(metadata),
        }
        if timeout_sec is not None:
            command_extras["timeout_sec"] = timeout_sec
        return SubmitTurnCommand.create(
            command_id=f"agent-forward:{request.call_id}",
            idempotency_key=f"agent-forward:{request.call_id}",
            run_id=f"agent-forward:{request.sid}:{request.call_id}",
            session_id=request.sid,
            message=message,
            attachments=request.payload.get("attachments", []),
            environment_snapshot=environment_snapshot,
            extras=command_extras,
            coordinates=TurnCoordinates(request.cid, request.sid, turn_id) if turn_id else None,
        )

    @staticmethod
    async def _send_cancelled(
        client: AgentClient,
        connection: typing.Any,
        runtime: AgentSessionRuntime,
        request: AgentForwardRequest,
        *,
        status_outbox: AgentStatusOutbox | None,
        reason: typing.Literal[
            "user_interrupted",
            "message_deleted",
            "client_shutdown"
        ]
    ) -> None:
        """提交取消回执并保留终态重发能力。"""
        if status_outbox is not None:
            await status_outbox.cancelled(
                request,
                session_id=runtime.session_id,
                reason=reason,
            )
            return None
        await client.send_task_cancelled(
            connection,
            session_id=runtime.session_id,
            cid=request.cid,
            sid=request.sid,
            call_id=request.call_id,
            reason=reason,
        )


class AgentInbox(object):
    """保存等待用户处理的服务端请求。"""

    def __init__(self) -> None:
        """初始化内存收件箱。"""
        self.items: list[AgentInboxItem] = []

    def add(self, request: AgentForwardRequest) -> AgentInboxItem:
        """加入一条待处理请求。"""
        item = AgentInboxItem(request=request)
        self.items.append(item)
        return item

    def find(self, message_id: str) -> AgentInboxItem | None:
        """按消息标识查找请求。"""
        for item in self.items:
            if item.request.message_id == message_id:
                return item
        return None

    def remove(self, message_id: str) -> AgentInboxItem:
        """从当前进程中移除一条收件箱消息。"""
        item = self.find(message_id)
        if item is None:
            raise KeyError(message_id)
        self.items.remove(item)
        return item

    def pending_items(self) -> list[AgentInboxItem]:
        """返回待处理请求列表。"""
        return [item for item in self.items if item.status == "pending"]

    def pending_count(self) -> int:
        """返回待处理请求数量。"""
        return len(self.pending_items())

    def next_pending(self) -> AgentInboxItem | None:
        """返回最早的待处理请求。"""
        pending = self.pending_items()
        return pending[0] if pending else None

    @staticmethod
    async def accept(
        item: AgentInboxItem,
        *,
        executor: AgentExecutor,
        host: SubscriptionHost,
        client: AgentClient,
        connection: typing.Any,
        runtime: AgentSessionRuntime,
        live_status: AgentLiveStatus,
        status_changed: typing.Callable[[], None] | None = None,
        turn_id: str | None = None,
        status_outbox: AgentStatusOutbox | None = None
    ) -> AgentInboxItem:
        """执行一条待处理请求并调整收件箱状态。"""
        if item.status != "pending":
            raise ValueError(f"agent inbox item is not pending: {item.request.message_id}")

        item.status = "running"
        if status_changed is not None:
            status_changed()
        try:
            await executor.execute(
                host,
                client,
                connection,
                runtime,
                item.request,
                live_status,
                turn_id=turn_id,
                status_outbox=status_outbox,
            )
        except asyncio.CancelledError:
            item.status = "pending"
            if status_changed is not None:
                status_changed()
            raise
        except Exception as exc:
            item.status = "failed"
            item.error = f"{type(exc).__name__}: {exc}"
            if status_changed is not None:
                status_changed()
            raise

        item.status = "completed"
        item.error = None

        if status_changed is not None:
            status_changed()
        return item

    async def accept_next(
        self,
        *,
        executor: AgentExecutor,
        host: SubscriptionHost,
        client: AgentClient,
        connection: typing.Any,
        runtime: AgentSessionRuntime,
        live_status: AgentLiveStatus
    ) -> AgentInboxItem | None:
        """执行最早的待处理请求。"""
        item = self.next_pending()
        if item is None:
            return None

        return await self.accept(
            item,
            executor=executor,
            host=host,
            client=client,
            connection=connection,
            runtime=runtime,
            live_status=live_status
        )


InboxContextCallback = typing.Callable[
    [
        AgentInboxItem,
        AgentClient,
        typing.Any,
        AgentSessionRuntime,
        AgentLiveStatus,
    ],
    None
]

InboxChangedCallback = typing.Callable[[], None]

ReceiptDisposition = typing.Literal["queued", "auto_run"]

ReceiptDispositionResolver = typing.Callable[[], ReceiptDisposition]


class InboxForwardHandler(object):
    """收到服务端请求后放入本地收件箱。"""

    def __init__(
        self,
        inbox: AgentInbox,
        context_callback: InboxContextCallback | None = None,
        changed_callback: InboxChangedCallback | None = None,
        disposition_resolver: ReceiptDispositionResolver | None = None,
        control_callback: Callable[[dict[str, JsonValue]], typing.Awaitable[None]] | None = None,
    ) -> None:
        """保存服务端请求收件箱。"""
        self.inbox = inbox
        self.context_callback = context_callback
        self.changed_callback = changed_callback
        self.disposition_resolver = disposition_resolver
        self.control_callback = control_callback

    async def handle_control(self, message: dict[str, JsonValue]) -> None:
        """把控制消息交给持有任务生命周期的订阅运行时。"""
        if self.control_callback is not None:
            await self.control_callback(message)

    def _receipt_disposition(self) -> ReceiptDisposition:
        """返回当前请求入箱后的处理意图。"""
        resolver = self.disposition_resolver
        if resolver is None:
            return "queued"
        return resolver()

    async def handle(
        self,
        host: SubscriptionHost,
        client: AgentClient,
        connection: typing.Any,
        runtime: AgentSessionRuntime,
        request: AgentForwardRequest,
        live_status: AgentLiveStatus
    ) -> None:
        """确认收到请求并放入本地收件箱。"""
        _ = host
        live_status.update(
            "Task Received", f"Queued {request.call_id}"
        )
        disposition = self._receipt_disposition()

        seen = get_runtime_message_cache(runtime)
        call_key = f"call:{request.call_id}"
        if request.message_id in seen or call_key in seen:
            await client.send_task_received(
                connection,
                session_id=runtime.session_id,
                cid=request.cid,
                sid=request.sid,
                call_id=request.call_id,
                acked_message_id=request.message_id,
                disposition=disposition,
            )
            observe(
                "agent.forward.skipped",
                message_id=request.message_id,
                reason="replay",
            )
            return None

        seen.add(request.message_id)
        seen.add(call_key)
        item = self.inbox.add(request)
        if self.context_callback is not None:
            self.context_callback(item, client, connection, runtime, live_status)

        try:
            await client.send_task_received(
                connection,
                session_id=runtime.session_id,
                cid=request.cid,
                sid=request.sid,
                call_id=request.call_id,
                acked_message_id=request.message_id,
                disposition=disposition,
            )
        finally:
            if self.changed_callback is not None:
                self.changed_callback()
        observe(
            "agent.forward.received",
            call_id=request.call_id,
            message_id=request.message_id,
            disposition=disposition,
        )


if __name__ == '__main__':
    pass
