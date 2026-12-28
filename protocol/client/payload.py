# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from protocol.schema.model_config import parse_model_context_config


def empty_primary_request_slot() -> dict[str, str]:
    """返回请求协议要求的空 primary 配置。"""
    return {
        "provider": "",
        "route": "",
        "model": "",
        "apikey": "",
        "base_url": "",
        "reasoning_effort": ""
    }


def normalize_request_slot(
    name: typing.Any,
    slot: dict[str, typing.Any]
) -> dict[str, typing.Any] | None:
    """规范化单个请求模型槽位。"""
    if name != "primary":
        return None

    if slot.get("enabled") is False:
        return empty_primary_request_slot()

    result = {
        key: value
        for key, value in slot.items()
        if key != "enabled"
    }
    result["provider"] = slot.get("kind")
    empty_slot = empty_primary_request_slot()

    empty_slot.update({
        key: str(result.get(key) or "").strip()
        for key in empty_slot
    })

    return {**empty_slot, **parse_model_context_config(slot)}


def request_llm_conf(pref_config: typing.Any) -> dict[str, typing.Any]:
    """生成请求侧模型配置，移除仅供本地偏好使用的字段。"""
    if not isinstance(pref_config, dict):
        return {"primary": empty_primary_request_slot()}

    result: dict[str, typing.Any] = {}

    for name, slot in pref_config.items():
        if name != "primary":
            continue
        if isinstance(slot, dict):
            normalized_slot = normalize_request_slot(name, slot)
            if normalized_slot is None:
                continue
            result[name] = normalized_slot

    if "primary" not in result:
        result["primary"] = empty_primary_request_slot()
    return result


if __name__ == '__main__':
    pass
