# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import re

DEFAULT_PROVIDER_ID = "openai-main"
DEFAULT_REASONING_EFFORT = "medium"
SUPPORTED_REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")
WIRE_APIS = ("responses", "chat", "anthropic")
PROVIDER_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


def is_valid_provider_id(value: str) -> bool:
    """只接受可安全用于配置路径的供应商标识。"""
    return bool(PROVIDER_ID_PATTERN.fullmatch(value))


if __name__ == '__main__':
    pass
