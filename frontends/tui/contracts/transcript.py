# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import (
    dataclass,
    field,
)
from pathlib import Path


@dataclass(frozen=True, slots=True)
class TranscriptExportResult(object):
    """描述记录导出回调返回的结构化结果。"""
    path: Path
    cell_count: int


@dataclass(frozen=True, slots=True)
class TranscriptBacktrackRequest(object):
    """描述从完整记录中重新编辑一条用户输入的请求。"""
    turn_id: str
    prompt: str
    attachments: tuple[dict[str, typing.Any], ...] = ()
    extras: dict[str, typing.Any] = field(default_factory=dict)


if __name__ == '__main__':
    pass
