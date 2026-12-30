# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

CUA_REPL_JS_INPUT_SCHEMA: dict[str, typing.Any] = {
    "type": "object",
    "properties": {
        "title": {
            "type": "string",
            "description": "用用户的语言简短说明本次操作，例如“检查页面布局”。不要包含代码、网址、路径或敏感信息。",
        },
        "code": {
            "type": "string",
            "description": "要在持久 JavaScript 内核中执行的代码。使用 console.log 输出结果。",
        },
        "timeout_ms": {
            "type": "integer",
            "minimum": 0,
            "default": 30000,
            "description": "本次执行的超时毫秒数；超时会重置内核。",
        },
    },
    "required": ["code"],
    "additionalProperties": False,
}

CUA_REPL_JS_RESET_INPUT_SCHEMA: dict[str, typing.Any] = {
    "type": "object",
    "properties": {},
    "additionalProperties": False,
}


if __name__ == '__main__':
    pass
