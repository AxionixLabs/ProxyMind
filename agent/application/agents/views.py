# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AgentSnapshot:
    """显示内核线程的只读状态，不持有执行队列或会话凭据。"""

    agent_id: str
    task_path: str
    status: str
    parent_agent_id: str | None = None
    activity: tuple[str, ...] = ()
    turn_count: int | None = None
    interruptible: bool = False


if __name__ == '__main__':
    pass
