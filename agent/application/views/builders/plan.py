# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from agent.application.views import (
    PlanItemView,
    PlanStatus,
    PlanUpdateView,
)


def build_plan_update_view(data: typing.Any) -> PlanUpdateView | None:
    """构建计划更新的结构化展示数据。"""
    if not isinstance(data, dict):
        return None

    explanation = data.get("explanation")
    if not isinstance(explanation, str):
        return None

    raw_plan = data.get("plan")
    if not isinstance(raw_plan, list) or (not raw_plan and not explanation.strip()):
        return None

    items: list[PlanItemView] = []

    for raw_item in raw_plan:
        if not isinstance(raw_item, dict):
            return None

        step = raw_item.get("step")
        status = raw_item.get("status")

        if not isinstance(step, str) or not step.strip():
            return None
        if status == "pending":
            normalized_status: PlanStatus = "pending"
        elif status == "in_progress":
            normalized_status = "in_progress"
        elif status == "completed":
            normalized_status = "completed"
        else:
            return None

        items.append(PlanItemView(
            step=step.strip(),
            status=normalized_status,
        ))

    return PlanUpdateView(
        explanation=explanation.strip(),
        items=tuple(items),
    )


if __name__ == '__main__':
    pass
