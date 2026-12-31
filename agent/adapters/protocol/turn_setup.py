# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import asyncio
import base64
import typing
from collections import Counter
from contextlib import contextmanager
from dataclasses import (
    dataclass,
    field,
)

from agent.adapters.protocol.native_history import load_turn_items
from agent.application.config.skills import (
    SkillSelection,
    has_plain_skill_reference,
)
from agent.application.turns.execution import TurnExecution
from agent.application.turns.run_result import RunResult
from agent.ports import (
    OutputSession,
    OutputSessionFactory,
    OutputSurfaceContext,
    TurnInputEventHandler,
    TurnSessionContextPort,
)
from agent.ports.transcript import TranscriptSink
from agent.protocol import ReviewIntent
from agent.protocol.commands import SteerTurnInput
from agent.protocol.json_value import (
    JsonValue,
    ThawedJsonValue,
    thaw_object,
)
from protocol.schema.identifiers import short_uid
from protocol.schema.review import (
    ReviewBaseBranchTarget,
    ReviewCommitTarget,
    ReviewCustomTarget,
    parse_review_target,
)
from protocol.schema.stream_events import (
    MarkerEvent,
    TurnInputAcceptedEvent,
    TurnInputDiscardedEvent,
)

if typing.TYPE_CHECKING:
    from protocol.eidos.client import (
        EidosClient,
        TurnSubmission,
    )
    from protocol.eidos.errors import JsonRpcError
    from protocol.schema.eidos import (
        ThreadItem,
        Turn,
    )

    from agent.adapters.protocol.native_config import NativeRuntime
    from agent.adapters.protocol.native_sessions import NativeSessions
    from agent.application.turns.context import TurnContext

Callback = typing.Callable[..., typing.Any]


def local_thread_options(execution: TurnExecution) -> dict[str, ThawedJsonValue]:
    """只为本机内核组装工作区、权限与宿主附加指令。"""
    ctx = execution.context
    params: dict[str, ThawedJsonValue] = {
        "cwd": ctx.cwd, "sandbox": ctx.permissions.sandbox_mode,
        "approvalPolicy": ctx.permissions.approval_policy,
        "approvalsReviewer": ctx.permissions.approvals_reviewer,
    }
    instructions = "\n".join(filter(None, (execution.system_message, *execution.additional_context)))
    if instructions:
        params["developerInstructions"] = instructions
    return params


def review_target(request: ReviewIntent) -> dict[str, ThawedJsonValue]:
    """把审查意图转换为内核的目标类型，优先使用冻结的分支基线。"""
    target = parse_review_target(request.to_dict()["target"])
    if isinstance(target, ReviewBaseBranchTarget):
        return {"type": "baseBranch", "branch": target.merge_base_sha or target.branch}
    if isinstance(target, ReviewCommitTarget):
        return {"type": "commit", "sha": target.sha, "title": target.title}
    if isinstance(target, ReviewCustomTarget):
        return {"type": "custom", "instructions": target.instructions}
    return {"type": "uncommittedChanges"}


def turn_inputs(
    message: str, attachments: typing.Iterable[typing.Mapping[str, JsonValue]], *, cloud: bool = False,
) -> list[dict[str, ThawedJsonValue]]:
    """将冻结的用户内容、图片和文本文件转换为内核输入。"""
    items: list[dict[str, ThawedJsonValue]] = [{"type": "text", "text": message}] if message else []
    for file in attachments:
        filename = "attachment" if cloud else file.get("filename") or "attachment"
        data = file.get("data_url")
        text = file.get("text")
        if file.get("kind") == "file" and isinstance(text, str) and text:
            items.append({"type": "text", "text": f"{filename}\n{text}"})
            continue
        if not isinstance(data, str) or ";base64," not in data:
            raise ValueError("无效的附件")
        if data.startswith("data:image/"):
            items.append({"type": "image", "url": data})
        else:
            try:
                text = base64.b64decode(data.split(",", 1)[1], validate=True).decode("utf-8")
            except ValueError as exc:
                raise ValueError("请使用图片或 UTF-8 文本附件") from exc
            items.append({"type": "text", "text": f"{filename}\n{text}"})
    return items


async def bound_inputs(
    runtime: NativeRuntime, client: EidosClient, ctx: TurnContext,
    message: str, attachments: typing.Iterable[typing.Mapping[str, JsonValue]],
) -> list[dict[str, ThawedJsonValue]]:
    """使用当前连接的目录绑定同名技能，路径只取自内核发现的启用项。"""
    from protocol.eidos.client import EidosError

    items = turn_inputs(message, attachments, cloud=bool(runtime.server_url))
    if runtime.server_url or not has_plain_skill_reference(message):
        return items
    try:
        catalog = await runtime.skill_catalog(client, ctx.cwd)
    except (EidosError, OSError, ValueError) as error:
        raise ValueError("无法核对当前工作区的技能，请稍后重试。") from error
    selection = SkillSelection.parse(runtime.skill_settings() if runtime.skill_settings else None)
    for skill in selection.mentioned(message, catalog):
        items.append({"type": "skill", "name": skill.name, "path": str(skill.entry)})
    return items


def _input_rejected(error: JsonRpcError) -> bool:
    """仅识别提交接口明确拒收的请求、方法、参数和队列过载错误。"""
    return error.code in {-32600, -32601, -32602, -32001}


async def submit_input(
    runtime: NativeRuntime, client: EidosClient, tid: str, execution: TurnExecution,
    review: ReviewIntent | None,
) -> TurnSubmission | RunResult:
    """按轮次身份提交一次，只有普通输入明确被拒收时才返回本地失败结果。"""
    from protocol.eidos.errors import JsonRpcError

    key = execution.context.turn_id
    if review is not None:
        return await client.review_once(tid, key, review_target(review))
    try:
        items = await bound_inputs(
            runtime, client, execution.context, execution.message, execution.input_payload.get("attachments", ()),
        )
    except ValueError as error:
        if client.receipts.turn(tid, key) is not None:
            raise
        return RunResult(status="failed", reason="input_rejected", error=str(error))
    try:
        return await client.submit_once(tid, key, items, {"clientUserMessageId": key})
    except JsonRpcError as error:
        if not _input_rejected(error):
            raise
        return RunResult(status="failed", reason="input_rejected", error=error.message)


@dataclass(slots=True)
class TurnInputReceipts:
    """按本轮追加消息标识分开记录排队结果和已进入上下文的消息。"""

    client: EidosClient
    tid: str
    turn_id: str
    key: str
    transcript: TranscriptSink
    input_event: TurnInputEventHandler | None
    outcomes: dict[str, tuple[SteerTurnInput, bool | None]] = field(default_factory=dict)
    committed: set[str] = field(default_factory=set)

    def observe(self, item: ThreadItem) -> None:
        """匹配已发出的追加输入，重复的开始、完成或回放只记一次。"""
        from protocol.schema.eidos import UserMessageThreadItem

        message = item.root
        if not isinstance(message, UserMessageThreadItem) or not message.client_id:
            return
        message_id = message.client_id
        entry = self.outcomes.get(message_id)
        if entry is None or entry[1] is False or message_id in self.committed:
            return
        value = entry[0]
        self.committed.add(message_id)
        payload: dict[str, ThawedJsonValue] = {"content": value.text, "client_message_id": message_id}
        if value.attachments:
            payload["attachments"] = [thaw_object(file, field_name="attachment") for file in value.attachments]
        self.transcript.append("message.created", actor="user", payload=payload)
        if self.input_event is not None:
            self.input_event(TurnInputAcceptedEvent(
                type="turn.input.accepted", turn_id=self.key, client_message_id=message_id,
            ))

    async def settle(self, turn: Turn) -> None:
        """只在历史完整且归属清晰时恢复已排队但被中断丢弃的输入。"""
        from protocol.eidos.client import EidosError
        from protocol.schema.eidos import (
            TurnItemsView,
            TurnStatus,
            UserMessageThreadItem,
        )

        pending = {
            key for key, (_, admission) in self.outcomes.items()
            if admission is not False and key not in self.committed
        }
        if not pending or turn.id != self.turn_id:
            return
        if turn.items_view is not TurnItemsView.full or not turn.items:
            try:
                async with asyncio.timeout(2):
                    turn = await load_turn_items(self.client, self.tid, turn)
            except (EidosError, OSError, ValueError):
                return
        ids = Counter(
            item.root.client_id for item in turn.items if isinstance(item.root, UserMessageThreadItem)
        )
        for item in turn.items:
            if isinstance(item.root, UserMessageThreadItem) and ids[item.root.client_id] == 1:
                self.observe(item)
        if (
            turn.status != TurnStatus.interrupted or self.input_event is None
            or ids[self.key] != 1 or None in ids or "" in ids
        ):
            return
        for message_id, (_, admission) in self.outcomes.items():
            if admission is True and message_id in pending and message_id not in ids:
                self.input_event(TurnInputDiscardedEvent(
                    type="turn.input.discarded", turn_id=self.key, client_message_id=message_id,
                ))


@contextmanager
def bind_turn_input(
    sessions: NativeSessions | None, client: EidosClient, tid: str, turn_id: str,
    execution: TurnExecution, transcript: TranscriptSink, input_event: TurnInputEventHandler | None,
    *, previous: TurnInputReceipts | None = None,
) -> typing.Iterator[TurnInputReceipts]:
    """在物理轮次存续期间绑定追加输入，仅在内核确认后写入本地消息。"""
    from protocol.eidos.client import EidosError
    from protocol.eidos.errors import JsonRpcError
    from protocol.schema.eidos import TurnSteerResponse

    ctx = execution.context
    if previous is not None and (previous.tid, previous.turn_id, previous.key) != (tid, turn_id, ctx.turn_id):
        raise ValueError("追加输入回执不属于当前轮次")
    receipts = previous or TurnInputReceipts(client, tid, turn_id, ctx.turn_id, transcript, input_event)
    receipts.client = client
    outcomes = receipts.outcomes

    async def steer(value: SteerTurnInput) -> bool | None:
        """只投递一次，无法确认时交给前端保留草稿。"""
        message_id = value.client_message_id
        if sessions is None or message_id == ctx.turn_id:
            return False
        if message_id in outcomes:
            previous, outcome = outcomes[message_id]
            return outcome if previous == value else None
        outcomes[message_id] = (value, None)
        try:
            items = await bound_inputs(sessions.runtime, client, ctx, value.text, value.attachments)
        except ValueError:
            outcomes[message_id] = (value, False)
            return False
        if sessions.controls.get(scope) is not steer:
            return False
        try:
            response = await client.request("turn/steer", {
                "threadId": tid, "expectedTurnId": turn_id,
                "clientUserMessageId": message_id, "input": items,
            }, response_model=TurnSteerResponse)
        except JsonRpcError as error:
            if _input_rejected(error):
                outcomes[message_id] = (value, False)
                return False
            return None
        except (EidosError, OSError, ValueError):
            return None
        if response.turn_id != turn_id:
            return None
        outcomes[message_id] = (value, True)
        return True

    scope = (ctx.cid, ctx.sid, ctx.turn_id)
    active = (tid, client)
    if sessions is not None:
        sessions.controls[scope] = steer
        sessions.active_threads[ctx.sid] = active
    try:
        if previous is None and input_event is not None:
            input_event(MarkerEvent(type="turn.started", cid=ctx.cid, sid=ctx.sid, turn_id=ctx.turn_id))
        yield receipts
    finally:
        if sessions is not None and sessions.controls.get(scope) is steer:
            del sessions.controls[scope]
            if sessions.active_threads.get(ctx.sid) is active:
                del sessions.active_threads[ctx.sid]


@dataclass(frozen=True, slots=True)
class StreamTurnCallbacks:
    """保存单轮流式执行使用的可选生命周期回调。"""

    input_context: Callback | None = None
    input_event: Callback | None = None
    stream_end: Callback | None = None
    interrupted: Callback | None = None

    @classmethod
    def from_options(
        cls,
        options: typing.Mapping[str, typing.Any],
    ) -> "StreamTurnCallbacks":
        """读取并校验生命周期回调。"""
        return cls(
            input_context=_optional_callback(
                options.get("on_turn_input_context", None),
                name="on_turn_input_context",
            ),
            input_event=_optional_callback(
                options.get("on_turn_input_event", None),
                name="on_turn_input_event",
            ),
            stream_end=_optional_callback(
                options.get("on_turn_stream_end", None),
                name="on_turn_stream_end",
            ),
            interrupted=_optional_callback(
                options.get("on_turn_interrupted", None),
                name="on_turn_interrupted",
            ),
        )


@dataclass(frozen=True, slots=True)
class PreparedStreamTurn:
    """固定本轮输出、回调和已解析技能。"""

    callbacks: StreamTurnCallbacks
    output_session: OutputSession


def prepare_stream_turn(
    execution: TurnExecution,
    options: typing.Mapping[str, typing.Any],
    *,
    session_factory: OutputSessionFactory | None = None,
) -> PreparedStreamTurn:
    """解析并固定一次流式模型执行所需的输入与输出边界。"""
    callbacks = StreamTurnCallbacks.from_options(options)

    if not isinstance(execution, TurnExecution):
        raise TypeError("turn_execution is required")

    context = execution.context
    session_context = context.session_context
    if context.agent.depth == 0 and not isinstance(
        session_context,
        TurnSessionContextPort,
    ):
        raise RuntimeError("turn session context is required")

    if callbacks.input_context is not None:
        callbacks.input_context(context)


    session_factory_value = options.get("session_factory")
    if session_factory_value is None:
        session_factory_value = session_factory
    session_factory = _resolve_output_session_factory(session_factory_value)

    surface_context = OutputSurfaceContext(
        surface_id=f"surface_{short_uid(20)}",
        cid=context.cid,
        sid=context.sid,
        turn_id=context.turn_id,
        agent_id=context.agent.agent_id,
    )
    output_session = session_factory(
        context.output_record_path,
        context=surface_context,
        animate=(
            session_context.animate
            if isinstance(session_context, TurnSessionContextPort)
            else True
        ),
    )
    if not isinstance(output_session, OutputSession):
        raise TypeError("session_factory must return OutputSession")
    if output_session.context != surface_context:
        raise ValueError("output session context does not match turn scope")
    return PreparedStreamTurn(
        callbacks=callbacks,
        output_session=output_session,
    )


def _optional_callback(
    value: typing.Any,
    *,
    name: str,
) -> Callback | None:
    """校验可选回调并返回可调用边界。"""
    if value is None:
        return None
    if not callable(value):
        raise TypeError(f"{name} must be callable")
    return value


def _resolve_output_session_factory(value: typing.Any) -> OutputSessionFactory:
    """解析单轮输出工厂并校验传入值。"""
    if value is None:
        raise RuntimeError("stream output session factory is required")
    if not callable(value):
        raise TypeError("session_factory must be callable")
    return value


if __name__ == '__main__':
    pass
