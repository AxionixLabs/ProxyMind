# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import httpx
import pytest

from agent.ports.conversation import LocalSessionsPort
from agent.ports import (
    ProtocolCommandError,
)
from agent.protocol import (
    ConversationForkReceipt,
    ForkPrompt,
)
from frontends.tui.features import conversation
class ForkHostStub(object):
    """提供会话分支功能测试所需的最小控制接口。"""

    def __init__(self) -> None:
        self.views = []
        self.started = []
        self.cleared = []
        self.bound = []
        self.resets = []
        self.stopped = None
        self.activity = SimpleNamespace(
            enabled=True,
        )
        self.conversation = SimpleNamespace(
            fork_source_available=True,
            snapshot=lambda: {
                "cid": "cid_source_12345678",
                "sid": "sid_source_1_abcdef",
            },
            history=SimpleNamespace(
                prepare_fork=self._prepare_fork,
                clear_fork=self._clear_fork,
            ),
            bind=self._bind,
            reset=self._reset,
        )
        self.frontend = SimpleNamespace(
            runtime=SimpleNamespace(active=True, begin_operation_status=self._start_operation),
            application=SimpleNamespace(
                emit=self.views.append,
                viewport=SimpleNamespace(width=80),
            ),
        )

    def _prepare_fork(
        self,
        cid,
        sid,
        before_turn_id="",
    ):
        assert (cid, sid) == (
            "cid_source_12345678",
            "sid_source_1_abcdef",
        )
        assert before_turn_id in {"", "turn_selected"}
        return "fork_request_0001"

    async def _bind(self, cid, sid, *, source):
        self.bound.append((cid, sid, source))
        return {"cid": cid, "sid": sid}

    async def _reset(self, *, reason, source):
        self.resets.append((reason, source))
        return {
            "cid": "cid_target_87654321",
            "sid": "sid_target_2_fedcba",
        }

    def _clear_fork(
        self,
        cid,
        sid,
        request_id,
        before_turn_id="",
    ):
        self.cleared.append((
            cid,
            sid,
            request_id,
            before_turn_id,
        ))

    async def _start_operation(self, snapshot):
        self.started.append(snapshot)


def _protocol_client(
    *,
    receipt: ConversationForkReceipt | None = None,
    error: BaseException | None = None,
) -> Mock:
    """构造只在 fork 用例中使用的协议命令端口。"""
    client = Mock(spec=LocalSessionsPort)
    client.fork_session = AsyncMock(
        return_value=receipt,
        side_effect=error,
    )
    return client


def _fork_receipt(
    *,
    prompt_source: str = "none",
    copied_items: int = 24,
    before_turn_id: str | None = None,
    prompt: ForkPrompt | None = None,
) -> ConversationForkReceipt:
    """返回 TUI fork 测试使用的稳定协议回执。"""
    if prompt_source not in {"none", "server", "client"}:
        raise ValueError("invalid prompt source")
    return ConversationForkReceipt(
        request_id="fork_request_0001",
        source_cid="cid_source_12345678",
        source_sid="sid_source_1_abcdef",
        prompt_source=prompt_source,
        cid="cid_target_87654321",
        sid="sid_target_2_fedcba",
        copied_items=copied_items,
        copied_turns=0 if before_turn_id else None,
        before_turn_id=before_turn_id,
        prompt=prompt,
    )


@pytest.mark.anyio
async def test_fork_switches_only_after_remote_copy_succeeds() -> None:
    host = ForkHostStub()

    async def request_fork(**kwargs):
        assert kwargs["request_id"] == "fork_request_0001"
        assert kwargs["prompt_source"] == "none"
        assert host.bound == []
        return _fork_receipt()

    protocol_client = _protocol_client()
    protocol_client.fork_session = AsyncMock(side_effect=request_fork)

    status = await conversation.fork_current_conversation(
        host,
        protocol_client,
    )
    conversation.render_fork_result(host, status)

    assert host.bound == [
        ("cid_target_87654321", "sid_target_2_fedcba", "tui")
    ]
    assert host.cleared == [
        (
            "cid_source_12345678",
            "sid_source_1_abcdef",
            "fork_request_0001",
            "",
        )
    ]
    assert host.started[0]()["items"][0]["name"] == "Fork"
    assert host.stopped is None
    result = next(view for view in host.views if view.type == "tui.fork.status")
    assert result.renderable.plain_text == (
        "■ Conversation forked. · 24 items"
    )


@pytest.mark.anyio
async def test_fork_uses_explicit_protocol_client() -> None:
    host = ForkHostStub()
    protocol_client = _protocol_client(receipt=_fork_receipt())

    status = await conversation.fork_current_conversation(
        host,
        protocol_client,
    )

    assert status.succeeded
    protocol_client.fork_session.assert_awaited_once_with(
        cid="cid_source_12345678",
        sid="sid_source_1_abcdef",
        request_id="fork_request_0001",
        prompt_source="none",
        before_turn_id=None,
    )


@pytest.mark.anyio
async def test_empty_conversation_starts_new_session_without_remote_fork(
) -> None:
    host = ForkHostStub()
    host.activity.enabled = False
    host.conversation.fork_source_available = False
    protocol_client = _protocol_client(
        error=AssertionError("empty conversation must not call /fork")
    )

    status = await conversation.fork_current_conversation(
        host,
        protocol_client,
    )

    assert status.succeeded
    assert status.source_session == (
        "cid_source_12345678",
        "sid_source_1_abcdef",
    )
    assert status.target_session == (
        "cid_target_87654321",
        "sid_target_2_fedcba",
    )
    assert status.snapshot()["summary"] == "New conversation started."
    assert host.resets == [("command:/fork-empty", "tui:fork-empty")]
    assert host.cleared == []
    assert host.started == []
    protocol_client.fork_session.assert_not_awaited()


@pytest.mark.anyio
async def test_source_missing_response_recovers_as_new_empty_session(
) -> None:
    host = ForkHostStub()
    host.activity.enabled = False

    protocol_client = _protocol_client(
        error=ProtocolCommandError(
            "source_missing",
            "conversation history is empty",
            details={"status_code": 404},
        ),
    )

    status = await conversation.fork_current_conversation(
        host,
        protocol_client,
    )

    assert status.succeeded
    assert status.snapshot()["summary"] == "New conversation started."
    assert host.cleared == [(
        "cid_source_12345678",
        "sid_source_1_abcdef",
        "fork_request_0001",
        "",
    )]
    assert host.resets == [("command:/fork-empty", "tui:fork-empty")]


@pytest.mark.anyio
async def test_retryable_fork_failure_keeps_pending_request() -> None:
    host = ForkHostStub()
    host.activity.enabled = False

    protocol_client = _protocol_client(
        error=ProtocolCommandError(
            "source_busy",
            "Conversation is busy. Try /fork again after the current turn finishes.",
            retryable=True,
            details={"status_code": 409},
        ),
    )

    status = await conversation.fork_current_conversation(
        host,
        protocol_client,
    )
    conversation.render_fork_result(host, status)

    assert host.bound == []
    assert host.cleared == []
    result = next(view for view in host.views if view.type == "tui.fork.status")
    assert result.renderable.plain_text == (
        "■ Conversation is busy. "
        "Try /fork again after the current turn finishes."
    )


@pytest.mark.anyio
async def test_bounded_fork_accepts_empty_source_prefix() -> None:
    host = ForkHostStub()
    host.activity.enabled = False

    async def request_fork(**kwargs):
        assert kwargs["before_turn_id"] == "turn_selected"
        assert kwargs["prompt_source"] == "server"
        return _fork_receipt(
            prompt_source="server",
            copied_items=0,
            before_turn_id="turn_selected",
            prompt=ForkPrompt(
                message="inspect this",
                attachments=(),
                extras={},
            ),
        )

    protocol_client = _protocol_client()
    protocol_client.fork_session = AsyncMock(side_effect=request_fork)

    status = await conversation.fork_current_conversation(
        host,
        protocol_client,
        before_turn_id="turn_selected",
    )

    assert status.succeeded
    assert status.prompt == ForkPrompt(
        message="inspect this",
        attachments=(),
        extras={},
    )
    assert host.bound == [
        ("cid_target_87654321", "sid_target_2_fedcba", "tui")
    ]
    assert host.cleared == [(
        "cid_source_12345678",
        "sid_source_1_abcdef",
        "fork_request_0001",
        "turn_selected",
    )]


@pytest.mark.anyio
async def test_bounded_fork_can_defer_target_binding() -> None:
    host = ForkHostStub()
    host.activity.enabled = False

    protocol_client = _protocol_client(receipt=_fork_receipt(
        prompt_source="server",
        copied_items=1,
        before_turn_id="turn_selected",
        prompt=ForkPrompt(message="inspect this"),
    ))

    status = await conversation.fork_current_conversation(
        host,
        protocol_client,
        before_turn_id="turn_selected",
        bind_target=False,
    )

    assert status.succeeded
    assert status.source_session == (
        "cid_source_12345678",
        "sid_source_1_abcdef",
    )
    assert status.target_session == (
        "cid_target_87654321",
        "sid_target_2_fedcba",
    )
    assert host.bound == []


@pytest.mark.anyio
async def test_bounded_fork_uses_fallback_prompt_when_remote_prompt_missing(
) -> None:
    host = ForkHostStub()
    host.activity.enabled = False
    fallback = ForkPrompt(
        message="local prompt",
        attachments=({"kind": "file", "file_key": "file_123"},),
        extras={"selection": {"x": 10, "y": 20}},
    )

    protocol_client = _protocol_client(receipt=_fork_receipt(
        prompt_source="client",
        copied_items=1,
        before_turn_id="turn_selected",
    ))

    status = await conversation.fork_current_conversation(
        host,
        protocol_client,
        before_turn_id="turn_selected",
        bind_target=False,
        fallback_prompt=fallback,
    )

    assert status.succeeded
    assert status.prompt == fallback
    assert status.target_session == (
        "cid_target_87654321",
        "sid_target_2_fedcba",
    )
    assert host.bound == []


if __name__ == '__main__':
    pass
