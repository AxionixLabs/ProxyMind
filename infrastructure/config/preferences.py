# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import copy
import typing

from infrastructure.config.session import ConfigSession
from observability import (
    observe,
    observe_exception,
)

MODEL_FIELDS = (
    "model", "model_provider", "model_reasoning_effort", "model_providers",
    "model_context_window", "model_auto_compact_token_limit",
)


class ConfigReader(typing.Protocol):
    """为偏好会话提供已解析的有效配置。"""

    def load(self, *, create: bool = True) -> dict[str, typing.Any]:
        """读取当前有效配置快照。"""


def config_to_preferences(config: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """按原生字段取得模型配置，不携带其他工作区设置。"""
    return {key: copy.deepcopy(config[key]) for key in MODEL_FIELDS if key in config}


def apply_primary_model_override(
    pref_config: dict[str, typing.Any], model: str | None,
) -> dict[str, typing.Any]:
    """仅覆盖本次执行的模型选择。"""
    return {**pref_config, "model": model.strip()} if model and model.strip() else pref_config


def provider_selections(raw: dict[str, typing.Any]) -> dict[str, tuple[str, dict[str, typing.Any]]]:
    """按供应商列出绑定的模型预设，当前预设优先，根选择保留原生写入位置。"""
    selections = {}
    for name, selection in raw.get("profiles", {}).items():
        provider = selection.get("model_provider", raw.get("model_provider"))
        if provider and (provider not in selections or name == raw.get("profile")):
            selections[provider] = name, {key: selection.get(key, raw.get(key, "")) for key in (
                "model", "model_reasoning_effort",
            )}
    root = raw.get("model_provider")
    if root and (not raw.get("profile") or root not in selections):
        selections[root] = "", raw
    return selections


def activate_provider(session: ConfigSession, provider_id: str) -> dict[str, typing.Any]:
    """切换到供应商对应的原生预设或根选择。"""
    raw = session.store.read_raw()
    if provider_id not in raw.get("model_providers", {}):
        raise ValueError(f"provider does not exist: {provider_id}")
    name, selection = provider_selections(raw).get(provider_id, ("", {}))
    if not selection.get("model"):
        raise ValueError(f"provider is incomplete: {provider_id}")
    if name:
        return session.update_user({("profile",): name})
    return session.delete_user([("profile",)]) if "profile" in raw else session.load()


class Preferences:
    """在会话中保存最近一次解析的模型配置。"""

    def __init__(self, config_reader: ConfigReader):
        """绑定当前配置来源。"""
        self._config_reader = config_reader
        self.prefs: dict[str, typing.Any] = {}

    def to_config(self) -> dict[str, typing.Any]:
        """返回独立的模型配置副本。"""
        return copy.deepcopy(self.prefs)

    async def load_pref(self) -> None:
        """刷新本地模型配置。"""
        try:
            self.prefs = config_to_preferences(self._config_reader.load())
        except (OSError, TypeError, ValueError) as error:
            observe_exception("preferences.source.fallback", error, level="WARNING", source="defaults")
            self.prefs = {}
        observe(
            "preferences.loaded",
            provider=self.prefs.get("model_provider"),
            model_configured=bool(self.prefs.get("model")),
        )


if __name__ == '__main__':
    pass
