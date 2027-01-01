# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Mapping

from protocol.schema.json_value import JsonValue

MODEL_OPTION_FIELDS = frozenset({
    "model_context_window",
    "model_auto_compact_token_limit",
    "image_input",
    "apply_patch",
})


class ModelContextConfig(typing.TypedDict, total=False):
    """声明模型配置中的可选 token 策略；解析后只包含有效的整数值。"""

    model_context_window: int
    model_auto_compact_token_limit: int


class ModelOptions(ModelContextConfig, total=False):
    """单个模型配置的可选声明。未指定的能力由客户端或内核采用默认值。"""

    image_input: bool
    apply_patch: bool


def parse_model_options(payload: Mapping[str, JsonValue], *, prefix: str = "") -> ModelOptions:
    """统一校验配置文件、偏好编辑和内核启动使用的模型选项。"""
    result: ModelOptions = {**parse_model_context_config(payload, prefix=prefix)}
    key: typing.Literal["image_input", "apply_patch"]
    for key in ("image_input", "apply_patch"):
        value = payload.get(key)
        if value is not None:
            if not isinstance(value, bool):
                raise ValueError(f"{prefix}{key} must be a boolean")
            result[key] = value
    return result


def parse_model_context_config(payload: Mapping[str, JsonValue], *, prefix: str = "") -> ModelContextConfig:
    """校验可选模型窗口与触发阈值，空值表示使用服务端模型配置。"""
    window = payload.get("model_context_window")
    limit = payload.get("model_auto_compact_token_limit")
    result: ModelContextConfig = {}
    if window is not None:
        if isinstance(window, bool) or not isinstance(window, int) or window <= 1:
            raise ValueError(f"{prefix}model_context_window must be an integer greater than 1")
        result["model_context_window"] = window
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError(f"{prefix}model_auto_compact_token_limit must be a positive integer")
        if isinstance(window, int) and limit >= window:
            raise ValueError(f"{prefix}model_auto_compact_token_limit must be smaller than model_context_window")
        result["model_auto_compact_token_limit"] = limit
    return result


if __name__ == '__main__':
    pass
