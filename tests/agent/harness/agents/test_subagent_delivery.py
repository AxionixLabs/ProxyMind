# -*- coding: utf-8 -*-

import asyncio
from unittest.mock import AsyncMock

import pytest

from agent.application.turns.context import AgentContext, TurnContext
from agent.harness.agents.delivery import (
    AgentActiveTurn,
)
from agent.adapters.agents.messages import SteeringMessageDelivery
from agent.ports.agent_messages import (
    AgentMessageReceipt,
    AgentMessageReceiptStatus,
)
from agent.stores.agents.mailbox import AgentMailboxStore
from agent.domain.policies import preset_permissions
from protocol.schema.stream_events import (
    MarkerEvent,
    TurnCompletedEvent,
    TurnInputAcceptedEvent,
)
from protocol.schema.turn_inputs import TurnInput


class _Delivery:
    def __init__(
        self,
        status: AgentMessageReceiptStatus | None = "accepted",
    ) -> None:
        self.status = status
        self.calls = []

    async def deliver(
        self,
        context: TurnContext,
        turn_input: TurnInput,
    ) -> AgentMessageReceipt | None:
        self.calls.append((context, turn_input))
        if self.status is None:
            return None
        return AgentMessageReceipt(
            status=self.status,
            turn_id=context.turn_id,
            client_message_id=turn_input.client_message_id,
        )


def _context() -> TurnContext:
    root = AgentContext.root("sid_root")
    worker = root.child("worker", "worker", agent_id="agent_worker")
    return TurnContext.create(
        agent=worker,
        cid="cid_test",
        sid="sid_worker",
        source="subagent",
        pref_config={},
        cwd="/workspace",
        permissions=preset_permissions("auto"),
        turn_id="turn_worker",
    )


def _message():
    context = _context()
    root = AgentContext.root(context.agent.root_session_id)
    mailbox = AgentMailboxStore()
    return mailbox.publish(
        "message",
        root,
        recipient=context.agent,
        message="avoid the database layer",
    )


def _turn_input(event) -> TurnInput:
    return TurnInput(
        client_message_id=event.event_id,
        text=event.message,
    )


@pytest.mark.anyio
async def test_active_turn_delivers_and_correlates_accepted_input() -> None:
    context = _context()
    port = _Delivery()
    active = AgentActiveTurn(context, port)
    event = _message()

    active.handle_event(MarkerEvent(
        type="turn.started",
        turn_id=context.turn_id,
    ))
    receipt = await active.deliver(event)

    delivered_context, turn_input = port.calls[0]
    assert receipt == AgentMessageReceipt(
        status="accepted",
        turn_id=context.turn_id,
        client_message_id=event.event_id,
    )
    assert delivered_context is context
    assert turn_input.client_message_id == event.event_id
    assert turn_input.text == event.message
    assert turn_input.extras["agent_mailbox"] == {
        "event_id": event.event_id,
        "source_agent_id": "root",
        "source_task_path": "/root",
        "recipient_agent_id": context.agent.agent_id,
        "recipient_task_path": context.agent.task_path,
    }
    assert active.handle_event(TurnInputAcceptedEvent(
        type="turn.input.accepted",
        turn_id=context.turn_id,
        client_message_id=event.event_id,
    )) is turn_input
    assert active.handle_event(TurnInputAcceptedEvent(
        type="turn.input.accepted",
        turn_id=context.turn_id,
        client_message_id=event.event_id,
    )) is None


@pytest.mark.anyio
async def test_active_turn_settles_duplicate_receipt_without_stream_event() -> None:
    context = _context()
    active = AgentActiveTurn(context, _Delivery("duplicate"))
    event = _message()
    active.handle_event(MarkerEvent(
        type="turn.started",
        turn_id=context.turn_id,
    ))

    receipt = await active.deliver(event)

    assert receipt is not None
    assert receipt.status == "duplicate"
    assert active.handle_event(TurnInputAcceptedEvent(
        type="turn.input.accepted",
        turn_id=context.turn_id,
        client_message_id=event.event_id,
    )) is None


@pytest.mark.anyio
async def test_active_turn_rejects_mismatched_delivery_receipt() -> None:
    class MismatchedDelivery:
        @staticmethod
        async def deliver(
            context: TurnContext,
            _turn_input: TurnInput,
        ) -> AgentMessageReceipt:
            return AgentMessageReceipt(
                status="accepted",
                turn_id=context.turn_id,
                client_message_id="another_event",
            )

    context = _context()
    active = AgentActiveTurn(context, MismatchedDelivery())
    event = _message()
    active.handle_event(MarkerEvent(
        type="turn.started",
        turn_id=context.turn_id,
    ))

    with pytest.raises(ValueError, match="does not match delivery"):
        await active.deliver(event)

    assert active.handle_event(TurnInputAcceptedEvent(
        type="turn.input.accepted",
        turn_id=context.turn_id,
        client_message_id=event.event_id,
    )) is None


@pytest.mark.anyio
async def test_active_turn_refuses_unready_settled_and_closed_delivery() -> None:
    context = _context()
    port = _Delivery()
    event = _message()
    unready = AgentActiveTurn(context, port, ready_timeout_sec=0.01)

    assert await unready.deliver(event) is None

    settled = AgentActiveTurn(context, port)
    settled.handle_event(MarkerEvent(
        type="turn.started",
        turn_id=context.turn_id,
    ))
    settled.handle_event(TurnCompletedEvent(
        type="turn.completed",
        turn_id=context.turn_id,
        status="completed",
        last_event_seq=2,
        completed_at=1.0,
    ))
    assert await settled.deliver(event) is None

    waiting = AgentActiveTurn(context, port)
    task = asyncio.create_task(waiting.deliver(event))
    await asyncio.sleep(0)
    waiting.close()
    assert await task is None
    assert port.calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("accepted", [True, False, None])
async def test_steering_delivery_only_confirms_local_acceptance(accepted):
    sessions = AsyncMock()
    sessions.steer.return_value = accepted
    context, event = _context(), _message()
    receipt = await SteeringMessageDelivery(sessions).deliver(context, _turn_input(event))
    sessions.steer.assert_awaited_once()
    cid, sid, turn_id, value = sessions.steer.await_args.args
    assert (cid, sid, turn_id) == (context.cid, context.sid, context.turn_id)
    assert value.client_message_id == event.event_id
    assert value.text == event.message
    if accepted:
        assert receipt == AgentMessageReceipt("accepted", context.turn_id, event.event_id)
    else:
        assert receipt is None
