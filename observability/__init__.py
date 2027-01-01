# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import json
import re
import traceback
import typing

from loguru import logger

__all__ = [
    "add_file_sink",
    "observe",
    "observe_exception",
    "remove_sink",
    "reset_sinks",
]

_SAFE_VALUE = re.compile(r"^[A-Za-z0-9._:/@+\\-]+$")
_MAX_FIELD_LENGTH = 320


def _format_field(value: typing.Any) -> str:
    """把日志字段转换为稳定的单行文本。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)

    structured = isinstance(value, (dict, list, tuple))
    if structured:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    else:
        text = str(value)

    text = " ".join(text.split())
    if len(text) > _MAX_FIELD_LENGTH:
        text = f"{text[:_MAX_FIELD_LENGTH - 3]}..."
    if structured:
        return text
    if text and _SAFE_VALUE.fullmatch(text):
        return text
    return json.dumps(text, ensure_ascii=False)


def observe(event: str, *, level: str = "DEBUG", **fields: typing.Any) -> None:
    """写入一条可检索的结构化行日志。"""
    parts = [f"event={_format_field(event)}"]
    parts.extend(
        f"{key}={_format_field(value)}"
        for key, value in fields.items()
        if value is not None
    )
    logger.log(level.upper(), "{}", " | ".join(parts))


def observe_exception(
    event: str,
    error: BaseException,
    *,
    level: str = "ERROR",
    include_message: bool = True,
    **fields: typing.Any,
) -> None:
    """记录异常来源和显式因果链，外部异常可省略正文，不采集局部变量或源码。"""
    chain: list[str] = []
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        frames = [
            f"{frame.f_code.co_name}:{line}"
            for frame, line in traceback.walk_tb(current.__traceback__)
        ]
        chain.append(" > ".join([type(current).__name__, *frames]))
        current = current.__cause__
    observe(
        event,
        level=level,
        **fields,
        error_type=type(error).__name__,
        error=str(error) if include_message else None,
        trace=chain if error.__traceback__ or error.__cause__ else None,
    )


def reset_sinks() -> None:
    """清理当前进程的全部日志 sink。"""
    logger.remove()


def add_file_sink(
    path: str,
    *,
    level: str,
    output_format: str,
    encoding: str,
    colorize: bool = False,
    enqueue: bool = True,
    backtrace: bool = False,
    diagnose: bool = False,
) -> int:
    """注册结构化文件 sink 并返回其句柄。"""
    return logger.add(
        path,
        level=level,
        format=output_format,
        encoding=encoding,
        colorize=colorize,
        enqueue=enqueue,
        backtrace=backtrace,
        diagnose=diagnose,
    )


def remove_sink(sink_id: int) -> None:
    """移除指定的日志 sink。"""
    logger.remove(sink_id)


if __name__ == '__main__':
    pass
