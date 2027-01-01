# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from pathlib import (
    Path,
    PurePath,
)

from infrastructure.config.preferences import config_to_preferences
from infrastructure.config.providers import (
    DEFAULT_REASONING_EFFORT,
    SUPPORTED_REASONING_EFFORTS,
)
from infrastructure.config.session import ConfigSession

WORKSPACE_LABEL_REFRESH: float = 5.0
WORKSPACE_LABEL_UNKNOWN: str = "?"


def ignored_tui_input(raw: str) -> bool:
    """判断 TUI 输入是否应仅换行并跳过请求链路。"""
    stripped = str(raw or "").strip()
    if not stripped:
        return True
    return stripped in {"$", "/", "\\"}


def workspace_display_label(
    runtime_root: typing.Optional[PurePath],
    *,
    home: typing.Optional[PurePath] = None
) -> str:
    """返回运行时 workspace 的 prompt 展示名称。"""
    if runtime_root is None:
        return WORKSPACE_LABEL_UNKNOWN

    try:
        resolved_root = normalize_display_path(runtime_root)
        home_root = normalize_display_path(home or Path.home())
    except (OSError, RuntimeError, ValueError):
        return WORKSPACE_LABEL_UNKNOWN

    if resolved_root == home_root:
        return "~"

    try:
        relative = resolved_root.relative_to(home_root)
    except ValueError:
        return str(resolved_root)

    relative_text = str(relative)
    if not relative_text:
        return "~"
    separator = "\\" if "\\" in relative_text else "/"
    return f"~{separator}{relative_text}"


def normalize_display_path(
    path: PurePath
) -> PurePath:
    """规范化真实路径；纯路径对象保持原平台风格。"""
    if isinstance(path, Path):
        return path.expanduser().resolve()
    return path


def primary_model_from_config(
    pref_config: dict[str, typing.Any],
    fallback: str = ""
) -> str:
    """从偏好配置中读取主模型名称。"""
    if "model" not in pref_config:
        return fallback
    return str(pref_config.get("model") or "")


def primary_model_prompt_label(
    pref_config: dict[str, typing.Any],
    fallback: str = ""
) -> str:
    """生成 prompt 中展示的主模型标签。"""
    model = primary_model_from_config(pref_config, fallback).strip()
    if not model:
        return model

    effort = str(pref_config.get("model_reasoning_effort") or "").strip()
    if not effort:
        return model

    return f"{model} {effort}"


def normalize_reasoning_effort(value: typing.Any) -> str:
    """规范化推理强度展示和写入值。"""
    text = str(value or "").strip().lower()
    if text in SUPPORTED_REASONING_EFFORTS:
        return text
    return DEFAULT_REASONING_EFFORT


async def save_primary_pref_field(
    session: ConfigSession,
    field: typing.Literal["model", "model_reasoning_effort"],
    value: str
) -> dict[str, typing.Any]:
    """将选择写入当前原生预设或根配置。"""
    normalized = str(value or "").strip()
    if field != "model" and not normalized:
        raise ValueError(f"{field} is empty")

    if field == "model_reasoning_effort":
        normalized = normalize_reasoning_effort(normalized)

    raw = session.store.read_raw()
    profile = raw.get("profile")
    path = ("profiles", profile, field) if profile else (field,)
    if profile and field == "model_reasoning_effort" and normalized == raw.get(field):
        if field in raw["profiles"][profile]:
            return config_to_preferences(session.delete_user([path]))
        return config_to_preferences(session.load())
    return config_to_preferences(session.update_user({path: normalized}))


if __name__ == '__main__':
    pass
