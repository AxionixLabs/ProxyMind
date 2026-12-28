# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from agent.ports.agent_messages import (
    AgentMessageContext,
    AgentMessageReceipt,
)
from agent.ports.conversation import LocalSessionsPort
from agent.protocol.commands import SteerTurnInput
from protocol.schema.turn_inputs import TurnInput


class SteeringMessageDelivery:
    """仅向当前宿主持有的活动轮次投递消息，不跨进程重试。"""

    def __init__(self, sessions: LocalSessionsPort | None = None) -> None:
        """没有活动会话时由调用方保留邮箱消息。"""
        self._sessions = sessions

    async def deliver(
        self, context: AgentMessageContext, turn_input: TurnInput,
    ) -> AgentMessageReceipt | None:
        """仅在内核确认接收后返回与原始消息匹配的回执。"""
        if self._sessions is None:
            return None
        value = SteerTurnInput(
            client_message_id=turn_input.client_message_id, text=turn_input.text,
            attachments=turn_input.attachments, extras=turn_input.extras,
        )
        accepted = await self._sessions.steer(context.cid, context.sid, context.turn_id, value)
        if not accepted:
            return None
        return AgentMessageReceipt(
            status="accepted", turn_id=context.turn_id, client_message_id=value.client_message_id,
        )


if __name__ == '__main__':
    pass
