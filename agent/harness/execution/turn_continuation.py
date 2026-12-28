# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from agent.application.turns.execution import TurnExecution

MAX_STOP_CONTINUATIONS = 3


def turn_continuation_count(execution: TurnExecution) -> int:
    """读取模型执行的续跑次数。"""
    value = execution.metadata.get("continuation_count")
    try:
        count = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, count)


if __name__ == '__main__':
    pass
