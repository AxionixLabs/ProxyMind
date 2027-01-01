# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import copy
import json
import typing
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from infrastructure.config.paths import default_state_home
from infrastructure.config.private_state import write_private_state
from infrastructure.config.providers import (
    DEFAULT_REASONING_EFFORT,
    SUPPORTED_REASONING_EFFORTS,
    is_valid_provider_id,
)
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import default_config_path
from metadata import const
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


@dataclass(frozen=True, slots=True)
class ProviderSelection:
    """仅供本机切换供应商使用，不携带凭据或服务配置。"""

    model: str = ""
    effort: str | None = None

    def __post_init__(self) -> None:
        """拒绝无效的本地记录和设置页输入。"""
        if not isinstance(self.model, str):
            raise ValueError("model must be a string")
        if self.effort is not None and self.effort not in SUPPORTED_REASONING_EFFORTS:
            raise ValueError("invalid model_reasoning_effort")


def _memory_path(session: ConfigSession) -> Path:
    """默认配置遵循状态目录设置，显式配置文件使用独立的同目录记忆。"""
    path = session.store.path
    if path == default_config_path():
        return default_state_home() / "provider-selections.json"
    return path.with_suffix(".providers.json")


def _read_memory(path: Path) -> dict[str, ProviderSelection]:
    """损坏的本地记忆不影响原生配置的读取。"""
    try:
        data = json.loads(path.read_text(encoding=const.CHARSET))
    except (FileNotFoundError, UnicodeError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    selections: dict[str, ProviderSelection] = {}
    for name, entry in data.items():
        if not is_valid_provider_id(name) or not isinstance(entry, dict):
            continue
        try:
            selections[name] = ProviderSelection(entry.get("model"), entry.get("effort"))
        except ValueError:
            continue
    return selections


def provider_selections(session: ConfigSession, raw: dict[str, typing.Any]) -> dict[str, ProviderSelection]:
    """当前选择始终以磁盘上的根字段为准，临时覆盖不参与记忆。"""
    saved = _read_memory(_memory_path(session))
    selections: dict[str, ProviderSelection] = {}
    for name, provider in raw.get("model_providers", {}).items():
        if name == raw.get("model_provider"):
            selections[name] = ProviderSelection(raw.get("model", ""), raw.get("model_reasoning_effort"))
        elif name in saved:
            selections[name] = saved[name]
        else:
            models = provider.get("models", {})
            model = next(iter(models)) if len(models) == 1 else ""
            selections[name] = ProviderSelection(model, DEFAULT_REASONING_EFFORT)
    return selections


@contextmanager
def remember_selection(
    session: ConfigSession, name: str | None, selection: ProviderSelection | None,
) -> typing.Iterator[None]:
    """在更新用户配置前保存本地选择，配置写入失败时还原记忆。"""
    if not name:
        yield
        return
    path = _memory_path(session)
    before = _read_memory(path)
    if before.get(name) == selection:
        yield
        return
    after = dict(before)
    if selection is None:
        del after[name]
    else:
        after[name] = selection

    def save(entries: dict[str, ProviderSelection]) -> None:
        """仅序列化供应商标识、模型和推理强度。"""
        if not entries:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = {key: {"model": item.model, "effort": item.effort} for key, item in entries.items()}
        write_private_state(path, json.dumps(data, ensure_ascii=False))

    save(after)
    committed = False
    try:
        yield
        committed = True
    finally:
        if not committed:
            save(before)


def save_model_field(
    session: ConfigSession, field: typing.Literal["model", "model_reasoning_effort"], value: str,
) -> dict[str, typing.Any]:
    """只持久化用户指定的字段，并以原始配置更新对应的本机记忆。"""
    raw = session.store.read_raw()
    provider = raw.get("model_provider")
    raw[field] = value
    choice = ProviderSelection(raw.get("model", ""), raw.get("model_reasoning_effort"))
    with remember_selection(session, provider, choice):
        return config_to_preferences(session.update_user(
            {(field,): value},
            ensure_effective={("model_provider",): provider, (field,): value},
        ))


def activate_provider(session: ConfigSession, provider_id: str) -> dict[str, typing.Any]:
    """保存离开的供应商，一次写入目标供应商的原生根字段。"""
    raw = session.store.read_raw()
    selections = provider_selections(session, raw)
    if provider_id not in selections:
        raise ValueError(f"provider does not exist: {provider_id}")
    target = selections[provider_id]
    if not target.model.strip():
        raise ValueError(f"provider is incomplete: {provider_id}")
    current = raw.get("model_provider")
    values: dict[tuple[str, ...], object] = {("model_provider",): provider_id, ("model",): target.model}
    removed: list[tuple[str, ...]] = []
    if target.effort is not None:
        values[("model_reasoning_effort",)] = target.effort
    elif "model_reasoning_effort" in raw:
        removed.append(("model_reasoning_effort",))
    with remember_selection(session, current, selections.get(current)):
        return session.update_user(
            values, delete_paths=removed, ensure_effective={("model_provider",): provider_id},
        )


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
