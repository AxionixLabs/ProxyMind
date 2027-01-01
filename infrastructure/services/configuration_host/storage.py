# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from infrastructure.config.preferences import (
    activate_provider,
    provider_selections,
)
from infrastructure.config.providers import (
    DEFAULT_REASONING_EFFORT,
    WIRE_APIS,
    is_valid_provider_id,
)
from infrastructure.config.session import ConfigSession

CAPABILITIES = ("context_window", "image_input", "apply_patch")
TOKEN = "experimental_bearer_token"


def load_pref(config_session: ConfigSession) -> dict[str, typing.Any]:
    """仅向设置页提供展示字段和凭据状态。"""
    raw = config_session.store.read_raw()
    active = config_session.load().get("model_provider", "")
    selections = provider_selections(raw)
    default_effort = raw.get("model_reasoning_effort", DEFAULT_REASONING_EFFORT)
    rows = []
    for name, info in raw.get("model_providers", {}).items():
        _, selection = selections.get(name, ("", {}))
        model = selection.get("model", "")
        options = info.get("models", {}).get(model, {})
        rows.append({
            "id": name, "name": info.get("name", name), "model": model,
            "wire_api": info.get("wire_api", "responses"), "base_url": info.get("base_url", ""),
            "model_reasoning_effort": selection.get("model_reasoning_effort") or default_effort,
            "token_configured": bool(info.get(TOKEN)), "ready": bool(model),
            "active": name == active,
            **{key: options[key] for key in CAPABILITIES if key in options},
        })
    return {
        "active_provider": active,
        "providers": rows,
        "wire_apis": list(WIRE_APIS),
        "model_reasoning_effort": default_effort,
        "model_auto_compact_token_limit": raw.get("model_auto_compact_token_limit"),
    }


def _save(
    session: ConfigSession, name: str, payload: dict[str, typing.Any], *, create: bool,
) -> dict[str, typing.Any]:
    """一次更新原生供应商、模型能力和对应的模型选择，保留未编辑的模型。"""
    if not is_valid_provider_id(name):
        raise ValueError("provider id must use letters, numbers, underscores, or hyphens")
    raw = session.store.read_raw()
    providers = raw.get("model_providers", {})
    if create == (name in providers):
        raise ValueError(f"provider already exists: {name}" if create else f"provider does not exist: {name}")
    allowed = {"id", "name", "model", "wire_api", "model_reasoning_effort", "base_url", TOKEN,
               "clear_token", "model_auto_compact_token_limit", *CAPABILITIES}
    if set(payload) - allowed:
        raise ValueError("unknown model configuration field")
    current = providers.get(name, {})
    display = clean_text(payload.get("name"), current.get("name", name))
    _validate_unique_provider_name(providers, display, excluded_id=name)
    selection_key, selection = provider_selections(raw).get(name, (name, {}))
    if not selection and selection_key in raw.get("profiles", {}):
        raise ValueError("profile name already in use")
    model = clean_text(payload.get("model", selection.get("model")))
    default_effort = raw.get("model_reasoning_effort", DEFAULT_REASONING_EFFORT)
    effort = payload.get("model_reasoning_effort", selection.get("model_reasoning_effort") or default_effort)
    prefix = ("profiles", selection_key) if selection_key else ()
    base = ("model_providers", name)
    values = {
        (*prefix, "model_provider"): name,
        (*prefix, "model"): model,
        (*base, "name"): display,
        (*base, "wire_api"): payload.get("wire_api", current.get("wire_api", "responses")),
        (*base, "base_url"): clean_text(payload.get("base_url", current.get("base_url"))),
    }
    removed = []
    effort_path = (*prefix, "model_reasoning_effort")
    if not selection_key or "model_reasoning_effort" not in raw or effort != default_effort:
        values[effort_path] = effort
    elif "model_reasoning_effort" in raw.get("profiles", {}).get(selection_key, {}):
        removed.append(effort_path)
    if payload.get("clear_token"):
        if TOKEN in current:
            removed.append((*base, TOKEN))
    elif clean_text(payload.get(TOKEN)):
        values[(*base, TOKEN)] = clean_text(payload[TOKEN])
    options = current.get("models", {}).get(model, {})
    for field in CAPABILITIES:
        if field not in payload:
            continue
        path = (*base, "models", model, field)
        if payload[field] is not None:
            if not model:
                raise ValueError("model is required for model capabilities")
            values[path] = payload[field]
        elif field in options:
            removed.append(path)
    limit = "model_auto_compact_token_limit"
    if limit in payload:
        if payload[limit] is not None:
            values[(limit,)] = payload[limit]
        elif limit in raw:
            removed.append((limit,))
    session.update_user(values, delete_paths=removed)
    return load_pref(session)


def create_provider(config_session: ConfigSession, raw: dict[str, typing.Any]) -> dict[str, typing.Any]:
    """创建供应商及其模型预设。"""
    if not isinstance(raw, dict):
        raise ValueError("invalid model settings")
    return _save(config_session, clean_text(raw.get("id")), raw, create=True)


def update_provider(
    config_session: ConfigSession, provider_id: str, raw: dict[str, typing.Any],
) -> dict[str, typing.Any]:
    """保存设置页对现有供应商的编辑。"""
    if not isinstance(raw, dict):
        raise ValueError("invalid model settings")
    return _save(config_session, provider_id, raw, create=False)


def set_active_provider(config_session: ConfigSession, provider_id: str) -> dict[str, typing.Any]:
    """激活现有模型预设。"""
    activate_provider(config_session, clean_text(provider_id))
    return load_pref(config_session)


def delete_provider(config_session: ConfigSession, provider_id: str) -> dict[str, typing.Any]:
    """移除供应商及引用它的预设，拒绝删除仍被使用的供应商。"""
    raw = config_session.store.read_raw()
    providers = raw.get("model_providers", {})
    if provider_id not in providers:
        raise ValueError(f"provider does not exist: {provider_id}")
    if provider_id == config_session.load().get("model_provider") and len(providers) > 1:
        raise ValueError("select another provider before deleting the active provider")
    paths = [("model_providers", provider_id)]
    if raw.get("model_provider") == provider_id:
        paths.extend((key,) for key in ("model_provider", "model") if key in raw)
    for key, profile in raw.get("profiles", {}).items():
        if profile.get("model_provider", raw.get("model_provider")) == provider_id:
            paths.append(("profiles", key))
            if raw.get("profile") == key:
                paths.append(("profile",))
    config_session.delete_user(paths)
    return load_pref(config_session)


def _validate_unique_provider_name(
    profiles: dict[str, typing.Any],
    name: str,
    *,
    excluded_id: str = ""
) -> None:
    """确保 Provider 展示名称在用户配置中唯一。"""
    normalized = name.casefold()
    for provider_id, raw in profiles.items():
        if provider_id == excluded_id or not isinstance(raw, dict):
            continue
        existing = clean_text(raw.get("name"), provider_id)
        if existing.casefold() == normalized:
            raise ValueError(f"provider name already exists: {name}")


def clean_text(value: typing.Any, default: str = "") -> str:
    """把输入转换为去空白字符串。"""
    text = str(value if value is not None else default).strip()
    return text or default


if __name__ == '__main__':
    pass
