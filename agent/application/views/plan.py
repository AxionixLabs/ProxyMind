# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import dataclass

PlanStatus: typing.TypeAlias = typing.Literal[
    "pending",
    "in_progress",
    "completed",
]


@dataclass(frozen=True, slots=True)
class PlanItemView:
    """描述计划中的单个步骤。"""

    step: str
    status: PlanStatus


@dataclass(frozen=True, slots=True)
class PlanUpdateView:
    """描述计划更新的展示数据。"""

    explanation: str
    items: tuple[PlanItemView, ...]


if __name__ == '__main__':
    pass
