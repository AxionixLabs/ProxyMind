# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import time
import typing

from agent.application.turns.compact_result import (
    CompactEvent,
    CompactResult,
)
from agent.ports.conversation import (
    LocalSessionHost,
    LocalSessionsPort,
)
from agent.ports import (
    CompactProgress,
    CompactionActivitySnapshot,
    ProtocolCommandClient,
    ProtocolCommandError,
)
from agent.ports.presentation import ApplicationView
from agent.ports.presentation import (
    StyledBlock,
    TextSpan,
)
from agent.protocol import ConversationForkReceipt
from frontends.terminal.mcp_status import (
    external_mcp_status_view,
    render_mcp_status_block,
)
from frontends.terminal.renderers.lifecycle import (
    render_compaction_completed,
    render_compaction_failed,
    render_compaction_observation_stopped,
)
from frontends.tui.adapters.clipboard import (
    ClipboardError,
    copy_text_to_clipboard
)
from frontends.tui.adapters.copy_targets import (
    AssistantCopyTarget,
    assistant_copy_targets,
)
from metadata import const
from observability import (
    observe,
    observe_exception,
)
from protocol.client.fork import ResubmittablePrompt
from protocol.schema.identifiers import valid_session_ids
from ..core.models import FragmentBlock
from ..core.models import (
    MenuDescriptionLayout,
    MenuOption,
    MenuRequest,
    STANDARD_MENU_FOOTER_HINT,
)
from ..core.styles import (
    BODY_STYLE,
    BRIGHT_STYLE,
    failure_text_block,
    fragment_block,
    interrupted_status_block,
)

PromptSource: typing.TypeAlias = typing.Literal[
    "none",
    "server",
    "client"
]


class ConversationCompactor(typing.Protocol):
    """描述前端触发会话压缩所需的应用用例。

    实现方持有压缩事务、Hook 和 Transcript 生命周期；前端只提供配置快照、来源和
    进度回调，不读取或修改压缩内部状态。
    """

    async def __call__(
        self,
        *,
        pref_config: dict[str, typing.Any],
        source: str,
        on_progress: CompactProgress | None = None,
    ) -> CompactResult:
        """执行一次会话压缩并返回稳定结果。"""
        ...


class ConversationCompactorFactory(typing.Protocol):
    """描述组合根按应用宿主绑定会话压缩用例的工厂。"""

    def __call__(self, host: object) -> ConversationCompactor:
        """返回只绑定当前应用生命周期的压缩用例。"""
        ...


if typing.TYPE_CHECKING:
    from ..application import TuiApplicationHost
    from ..runtime.ports import MenuSelectionPort


def _present(
    host: "TuiApplicationHost",
    renderable: FragmentBlock | StyledBlock | None = None,
    *,
    view_type: str = "tui.command"
) -> None:
    """发送一项会话功能展示。"""
    host.frontend.application.emit(ApplicationView(
        type=view_type,
        renderable=renderable,
    ))


def render_compact_result(host: "TuiApplicationHost", status: "CompactLiveStatus") -> None:
    """展示上下文压缩的最终状态。"""
    result = status.result
    if result is None:
        return
    if not status.notice_presented:
        block = (
            render_compaction_completed(result.latency_ms)
            if result.outcome == "completed"
            else render_compaction_observation_stopped(result.message) if result.outcome == "unknown"
            else render_compaction_failed(result.message)
        )
        _present(host, block, view_type="tui.compact.status")
        status.notice_presented = True
    if result.continuation_message and not status.continuation_presented:
        _present(host, failure_text_block(result.continuation_message))
        status.continuation_presented = True


async def confirm_archive_session(runtime: "MenuSelectionPort") -> bool:
    """显示当前会话归档确认菜单并返回用户是否确认。"""
    selected = await runtime.select_menu(MenuRequest(
        title="Archive this session?",
        status="Archive the current session and exit.",
        body=(
            f"Are you sure? This will archive the current session "
            f"and exit {const.APP_DESC}",
        ),
        view_id="conversation:archive-confirm",
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
        options=(
            MenuOption(
                value=False,
                label="No, don't archive",
                detail="Return to the current session",
            ),
            MenuOption(
                value=True,
                label="Yes, archive and exit",
                detail="Archive this session now",
            ),
        ),
        selected=0,
    ))
    return selected is True


async def confirm_delete_session(
    runtime: "MenuSelectionPort",
    *,
    cid: str,
    sid: str,
) -> bool:
    """显示当前会话删除确认菜单并返回用户是否确认。"""
    selected = await runtime.select_menu(MenuRequest(
        title="Delete this session?",
        body=("Cannot be undone. Subagent threads will also be deleted.",),
        body_wrap=True,
        view_id=f"conversation:delete-confirm:{cid}:{sid}",
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
        options=(
            MenuOption(
                value=False,
                label="No, keep this session",
                detail="Return to the current session",
            ),
            MenuOption(
                value=True,
                label="Yes, delete and exit",
                detail="Permanently delete this session now",
            ),
        ),
        selected=0,
    ))
    return selected is True


class CompactLiveStatus:
    """记录上下文压缩的流式阶段状态。"""

    def __init__(self) -> None:
        self._message: str = "Context compacting..."
        self._done: bool = False
        self._result: CompactResult | None = None
        self._started_at: float | None = None
        self._item_id: str = ""
        self._event: CompactEvent | None = None
        self.notice_presented: bool = False
        self.continuation_presented: bool = False

    @property
    def result(self) -> CompactResult | None:
        """返回已经结算的压缩事实及独立的后续控制结果。"""
        if self._result is not None:
            return self._result
        event = self._event
        if event is None or event.status == "started":
            return None
        return CompactResult(outcome=event.status, message=event.message, event=event)

    def snapshot(self) -> CompactionActivitySnapshot:
        """返回当前前台压缩活动的状态快照。"""
        return CompactionActivitySnapshot(self._started_at, self._done, self._message)

    def running(self, event: CompactEvent) -> None:
        """更新压缩进行中的提示。"""
        if self._done:
            return
        self._event = event
        if self._item_id != event.item_id or self._started_at is None:
            self._started_at = time.perf_counter()
            self._item_id = event.item_id
        self._message = event.message or "Context compacting..."
        self._done = event.status != "started"

    def finish(self, result: CompactResult) -> None:
        """保留压缩终态，不用后续 Hook 的决定改写完成事实。"""
        self._result = result
        self._message = result.message
        self._done = True

    def failed(self, message: str) -> None:
        """更新压缩失败提示。"""
        self.finish(CompactResult(
            outcome="failed",
            message=message or "Context compaction failed. Please try again.",
        ))


class ForkLiveStatus(object):
    """记录会话分支操作的阶段状态。"""

    def __init__(self) -> None:
        self._message = "Forking conversation..."
        self._state = "linking"
        self._done = False
        self._prompt: ResubmittablePrompt | None = None
        self._source_session: tuple[str, str] | None = None
        self._target_session: tuple[str, str] | None = None

    @property
    def succeeded(self) -> bool:
        """返回会话分支是否已经成功完成。"""
        return self._done and self._state == "ready"

    @property
    def prompt(self) -> ResubmittablePrompt | None:
        """返回分支轮次对应的可重提交输入。"""
        return self._prompt

    @property
    def source_session(self) -> tuple[str, str] | None:
        """返回分支操作使用的源会话游标。"""
        return self._source_session

    @property
    def target_session(self) -> tuple[str, str] | None:
        """返回分支操作创建的目标会话游标。"""
        return self._target_session

    def snapshot(self) -> dict[str, typing.Any]:
        """返回复用对话操作动画的状态快照。"""
        return {
            "summary": self._message,
            "done": self._done,
            "detail_limit": 0,
            "items": [
                {
                    "name": "Fork",
                    "state": self._state,
                }
            ],
        }

    def completed(
        self,
        copied_items: int,
        *,
        prompt: ResubmittablePrompt | None = None,
        source_session: tuple[str, str] | None = None,
        target_session: tuple[str, str] | None = None
    ) -> None:
        """更新分支创建完成状态。"""
        suffix = f" · {copied_items} items" if copied_items > 0 else ""
        self._message = f"Conversation forked.{suffix}"
        self._state = "ready"
        self._done = True
        self._prompt = prompt
        self._source_session = source_session
        self._target_session = target_session

    def failed(self, message: str) -> None:
        """更新分支创建失败状态。"""
        self._message = message or "Conversation fork failed. Try /fork again."
        self._state = "failed"
        self._done = True

    def created_empty(
        self,
        *,
        source_session: tuple[str, str],
        target_session: tuple[str, str],
    ) -> None:
        """记录空来源直接切换到新会话的结果。"""
        self._message = "New conversation started."
        self._state = "ready"
        self._done = True
        self._source_session = source_session
        self._target_session = target_session


async def _replace_empty_fork_source(
    host: "TuiApplicationHost",
    status: ForkLiveStatus,
    source: dict[str, str],
    *,
    event: str,
    request_id: str = "",
) -> ForkLiveStatus:
    """把没有远端历史的分支请求转换为新会话。"""
    target = await host.conversation.reset(
        reason="command:/fork-empty",
        source="tui:fork-empty",
    )
    status.created_empty(
        source_session=(source["cid"], source["sid"]),
        target_session=(target["cid"], target["sid"]),
    )
    observe(
        event,
        reason="empty_source" if not request_id else "source_missing",
        source_cid=source["cid"],
        source_sid=source["sid"],
        cid=target["cid"],
        sid=target["sid"],
        request_id=request_id,
    )
    return status


def compact_animation_enabled(host: "TuiApplicationHost") -> bool:
    """返回当前运行是否启用压缩动画。"""
    return host.activity.enabled


async def compact_current_conversation(
    host: "TuiApplicationHost",
    compactor: ConversationCompactor,
    *,
    pref_config: dict[str, typing.Any],
) -> CompactLiveStatus:
    """压缩当前会话上下文。"""
    status = CompactLiveStatus()

    if compact_animation_enabled(host):
        observe("compact.animation.start")
        await host.activity.start_compact(status.snapshot)

    def present_progress(event: CompactEvent) -> None:
        """在远端终态确认后立即交接压缩记录，后续 Hook 继续占有操作屏障。"""
        status.running(event)
        if event.status != "started":
            render_compact_result(host, status)

    result = await compactor(
        pref_config=pref_config,
        source="tui",
        on_progress=present_progress,
    )

    status.finish(result)

    return status


async def fork_current_conversation(
    host: "TuiApplicationHost",
    protocol_client: LocalSessionsPort | ProtocolCommandClient,
    *,
    before_turn_id: str = "",
    bind_target: bool = True,
    fallback_prompt: ResubmittablePrompt | None = None,
) -> ForkLiveStatus:
    """复制完整或指定轮次之前的上下文并按需切换会话标识。"""
    source = host.conversation.snapshot()
    boundary = str(before_turn_id or "").strip()
    status = ForkLiveStatus()

    if (
        bind_target
        and not boundary
        and not host.conversation.fork_source_available
    ):
        return await _replace_empty_fork_source(
            host,
            status,
            source,
            event="conversation.fork.skipped",
        )

    request_id = host.conversation.history.prepare_fork(
        source["cid"],
        source["sid"],
        boundary,
    )
    prompt_source: PromptSource = "none"
    if boundary:
        prompt_source = "server" if fallback_prompt is None else "client"

    observe(
        "conversation.fork.start",
        cid=source["cid"],
        sid=source["sid"],
        request_id=request_id,
        before_turn_id=boundary,
    )

    try:
        if host.activity.enabled and host.frontend.runtime.active:
            observe("conversation.fork.animation.start")
            await host.frontend.runtime.begin_operation_status(status.snapshot)

        sessions = host.local_sessions if isinstance(host, LocalSessionHost) else protocol_client
        receipt = await sessions.fork_session(
            cid=source["cid"],
            sid=source["sid"],
            request_id=request_id,
            prompt_source=prompt_source,
            before_turn_id=boundary or None,
        )
        result = _fork_receipt_values(receipt)

        target_cid = str(result.get("cid") or "").strip()
        target_sid = str(result.get("sid") or "").strip()
        copied_items = _positive_int(result.get("copied_items"))
        prompt = result.get("prompt")

        if boundary and not isinstance(prompt, ResubmittablePrompt):
            prompt = fallback_prompt

        if boundary and not isinstance(prompt, ResubmittablePrompt):
            host.conversation.history.clear_fork(
                source["cid"],
                source["sid"],
                request_id,
                boundary,
            )
            status.failed("Conversation fork returned an invalid prompt.")
            observe(
                "conversation.fork.failed",
                level="ERROR",
                reason="invalid_prompt",
                request_id=request_id,
            )
            return status

        if not valid_session_ids(target_cid, target_sid):
            host.conversation.history.clear_fork(
                source["cid"],
                source["sid"],
                request_id,
                boundary,
            )

            status.failed("Conversation fork returned invalid session IDs.")

            observe(
                "conversation.fork.failed",
                level="ERROR",
                reason="invalid_target",
                request_id=request_id,
            )
            return status

        bound_cid = target_cid
        bound_sid = target_sid

        if bind_target:
            bound = await host.conversation.bind(
                target_cid,
                target_sid,
                source="tui",
            )
            if bound is None:
                host.conversation.history.clear_fork(
                    source["cid"],
                    source["sid"],
                    request_id,
                    boundary,
                )

                status.failed("Conversation fork returned invalid session IDs.")

                observe(
                    "conversation.fork.failed",
                    level="ERROR",
                    reason="invalid_target",
                    request_id=request_id,
                )
                return status

            bound_cid = bound["cid"]
            bound_sid = bound["sid"]

        host.conversation.history.clear_fork(
            source["cid"],
            source["sid"],
            request_id,
            boundary,
        )

        status.completed(
            copied_items,
            prompt=prompt if isinstance(prompt, ResubmittablePrompt) else None,
            source_session=(source["cid"], source["sid"]),
            target_session=(bound_cid, bound_sid),
        )

        observe(
            "conversation.fork.complete",
            source_cid=source["cid"],
            source_sid=source["sid"],
            cid=bound_cid,
            sid=bound_sid,
            request_id=request_id,
            copied_items=copied_items,
            before_turn_id=boundary,
        )

    except asyncio.CancelledError:
        observe(
            "conversation.fork.interrupted",
            level="WARNING",
            request_id=request_id,
        )
        raise

    except ProtocolCommandError as error:
        error_code = error.code
        if bind_target and not boundary and error_code == "source_missing":
            host.conversation.history.clear_fork(
                source["cid"],
                source["sid"],
                request_id,
                boundary,
            )
            return await _replace_empty_fork_source(
                host,
                status,
                source,
                event="conversation.fork.recovered",
                request_id=request_id,
            )

        if not error.retryable:
            host.conversation.history.clear_fork(
                source["cid"],
                source["sid"],
                request_id,
                boundary,
            )
        status.failed(error.message)

        observe(
            "conversation.fork.failed",
            level="WARNING" if error.retryable else "ERROR",
            reason=error_code or error.details.get("status_code") or "request_failed",
            request_id=request_id,
        )

    except Exception as error:
        message = str(error).strip()
        detail = f": {message}" if message else ""
        status.failed(
            f"Conversation fork failed: {type(error).__name__}{detail}"
        )
        observe_exception(
            "conversation.fork.failed",
            error,
            request_id=request_id,
        )

    return status


def _fork_receipt_values(receipt: ConversationForkReceipt) -> dict[str, typing.Any]:
    """把协议分支回执转换为 TUI 展示层所需的稳定字段。"""
    values: dict[str, typing.Any] = {
        "request_id": receipt.request_id,
        "source_cid": receipt.source_cid,
        "source_sid": receipt.source_sid,
        "prompt_source": receipt.prompt_source,
        "cid": receipt.cid,
        "sid": receipt.sid,
        "copied_items": receipt.copied_items,
    }
    if receipt.copied_turns is not None:
        values["copied_turns"] = receipt.copied_turns
    if receipt.before_turn_id is not None:
        values["before_turn_id"] = receipt.before_turn_id
    if receipt.prompt is not None:
        values["prompt"] = ResubmittablePrompt(
            message=receipt.prompt.message,
            attachments=tuple(
                dict(item) for item in receipt.prompt.attachments
            ),
            extras=dict(receipt.prompt.extras),
        )
    return values


def render_fork_result(host: "TuiApplicationHost", status: ForkLiveStatus) -> None:
    """展示会话分支操作的最终状态。"""
    view = external_mcp_status_view(status.snapshot(), detail_limit=0)

    block = render_mcp_status_block(
        view,
        terminal_width=host.frontend.application.viewport.width,
    )
    if not block.plain_text:
        return None

    _present(host, block, view_type="tui.fork.status")
    _present(host, view_type="tui.gap")


def render_fork_failure(host: "TuiApplicationHost", error: BaseException) -> None:
    """展示会话分支操作的未处理失败。"""
    message = str(getattr(error, "message", "") or str(error)).strip()

    status = ForkLiveStatus()
    status.failed(message or "Conversation fork failed. Try /fork again.")

    render_fork_result(host, status)


def render_fork_interrupted(host: "TuiApplicationHost") -> None:
    """展示会话分支操作被中断的状态。"""
    _present(
        host,
        interrupted_status_block("Conversation fork"),
        view_type="tui.fork.interrupted",
    )
    _present(host, view_type="tui.gap")


def render_compact_failure(host: "TuiApplicationHost", error: BaseException) -> None:
    """展示上下文压缩未处理异常的最终状态。"""
    message = str(error).strip()

    detail = (
        f": {type(error).__name__}: {message}"
        if message
        else f": {type(error).__name__}"
    )

    status = CompactLiveStatus()
    status.failed(f"Context compaction failed{detail}")

    render_compact_result(host, status)


def _positive_int(value: typing.Any) -> int:
    """把正整数统计值规范化为非负整数。"""
    if isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


async def copy_last_assistant_reply(
    runtime: "MenuSelectionPort",
    host: "TuiApplicationHost",
) -> None:
    """选择最近 assistant 回复中的整体、代码块或引用并复制。"""
    snapshot = host.conversation.assistant_reply_snapshot()
    source = snapshot.source if snapshot is not None else ""
    targets = assistant_copy_targets(source)
    if not targets:
        _present(host, failure_text_block("No agent response to copy"))
        _present(host, view_type="tui.gap")
        return None

    selected = await runtime.select_menu(MenuRequest(
        title="Copy from response",
        view_id="conversation:copy-response",
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
        body_preserve_spacing=True,
        options=tuple(
            MenuOption(
                value=target,
                label=target.label,
                detail=target.description,
                selected_body=(target.text,),
            )
            for target in targets
        ),
    ))
    if not isinstance(selected, AssistantCopyTarget):
        return None

    await _copy_assistant_target(host, selected)


async def copy_whole_assistant_reply(
    host: "TuiApplicationHost",
    *,
    source: str | None = None,
) -> None:
    """按 Codex Ctrl+O 语义直接复制最近 assistant 整体回复。"""
    snapshot = host.conversation.assistant_reply_snapshot()
    if source is not None:
        frozen_source = source
    elif snapshot is not None:
        frozen_source = snapshot.source
    else:
        frozen_source = ""
    targets = assistant_copy_targets(frozen_source)
    if not targets:
        _present(host, failure_text_block("No agent response to copy"))
        _present(host, view_type="tui.gap")
        return None
    target = AssistantCopyTarget(
        label="last message",
        text=targets[0].text,
        description=targets[0].description,
    )
    await _copy_assistant_target(host, target)


async def _copy_assistant_target(
    host: "TuiApplicationHost",
    target: AssistantCopyTarget,
) -> None:
    """执行一次已冻结候选的剪贴板写入并展示稳定结果。"""

    try:
        await copy_text_to_clipboard(target.text)
    except ClipboardError as error:
        _present(host, failure_text_block(f"Copy failed: {error}"))
        _present(host, view_type="tui.gap")
        return None

    _present(host, fragment_block(
        TextSpan("• ", BODY_STYLE),
        TextSpan(
            f"Copied {target.label} to clipboard",
            BRIGHT_STYLE,
        ),
    ))
    _present(host, view_type="tui.gap")


if __name__ == '__main__':
    pass
