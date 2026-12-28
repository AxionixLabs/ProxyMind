# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from .approval import (
    ApprovalReviewView,
    ApprovalView,
)
from .hooks import HookRunView
from .patch import PatchView
from .plan import (
    PlanStepsStartView,
    PlanUpdateView,
)
from .progress import ProgressView
from .run import (
    ContextCompactionView,
    FailureView,
    LifecycleView,
    RunCompletedView,
    RunIncompleteView,
    RunStartedView,
)
from .tools import (
    GenericToolResultView,
    NativeToolResultView,
    ToolStartView,
)

PresentationView: typing.TypeAlias = (
    RunStartedView
    | RunCompletedView
    | RunIncompleteView
    | ApprovalView
    | ApprovalReviewView
    | HookRunView
    | ToolStartView
    | GenericToolResultView
    | NativeToolResultView
    | PatchView
    | PlanUpdateView
    | PlanStepsStartView
    | FailureView
    | ContextCompactionView
    | LifecycleView
    | ProgressView
)


class PresentationSink(typing.Protocol):
    """接收跨前端共享的应用展示结果。"""

    async def emit(self, view: PresentationView) -> None:
        """发送一项结构化展示数据。"""
        ...


if __name__ == '__main__':
    pass
