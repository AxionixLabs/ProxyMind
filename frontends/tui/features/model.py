# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import re
import typing

from agent.ports.presentation import (
    ApplicationSink,
    ApplicationView
)
from agent.ports.presentation import TextSpan
from infrastructure.config.preferences import config_to_preferences
from infrastructure.config.providers import DEFAULT_REASONING_EFFORT
from infrastructure.config.session import ConfigSession
from .context import (
    normalize_reasoning_effort,
    save_primary_pref_field
)
from ..core.models import (
    FragmentBlock,
    MenuDescriptionLayout,
    MenuOption,
    MenuRequest,
    STANDARD_MENU_FOOTER_HINT
)
from ..core.styles import (
    ACCENT_STYLE,
    BODY_STYLE,
    BRIGHT_STYLE,
    FAILURE_STYLE,
    MUTED_STYLE,
    command_result_block,
    failure_text_block,
    fragment_block,
    text_block
)

if typing.TYPE_CHECKING:
    from ..application import TuiApplicationHost
    from ..runtime.ports import MenuSelectionPort

MODEL_EFFORT_OPTIONS: tuple[tuple[str, str, str], ...] = (
    ("low", "Low", "Lower reasoning, prioritizes speed"),
    ("medium", "Medium", "Default level, balances speed and quality"),
    ("high", "High", "Higher reasoning, improves quality on complex tasks"),
    ("xhigh", "Extra high", "Highest reasoning, for difficult tasks"),
)
ReasoningEffortDirection: typing.TypeAlias = typing.Literal["lower", "raise"]


def next_model_reasoning_effort(
    current_effort: str,
    direction: ReasoningEffortDirection,
) -> str | None:
    """按当前产品支持的顺序返回相邻推理强度。"""
    normalized = normalize_reasoning_effort(current_effort)
    values = tuple(value for value, _label, _detail in MODEL_EFFORT_OPTIONS)
    current_index = values.index(normalized)
    offset = -1 if direction == "lower" else 1
    next_index = current_index + offset
    if next_index < 0 or next_index >= len(values):
        return None
    return values[next_index]


def reasoning_effort_boundary_status_block(
    effort: str,
    direction: ReasoningEffortDirection,
) -> FragmentBlock:
    """生成推理强度快捷键到达边界时的 Codex 同义提示。"""
    normalized = normalize_reasoning_effort(effort)
    labels = {
        value: label.lower()
        for value, label, _detail in MODEL_EFFORT_OPTIONS
    }
    boundary = "lowest" if direction == "lower" else "highest"
    return fragment_block(
        TextSpan("• ", BODY_STYLE),
        TextSpan(
            "Reasoning is already at the "
            f"{boundary} level ({labels[normalized]}).",
            BRIGHT_STYLE,
        ),
    )


async def exchange_pref_value(
    application: ApplicationSink,
    matcher: re.Match[str],
    pref_command: typing.Literal["model", "apikey", "base-url"],
) -> typing.Optional[str]:
    """解析模型偏好类指令，并给出交互提示。"""
    if pref_command == "model":
        return matcher.group(1).strip() if matcher.group(1) else ""

    if pref_name := matcher.group(1).strip() if matcher.group(1) else None:
        return pref_name

    help_by_command = {
        "model": "<model> (Model name or ID)",
        "apikey": "<apikey> (Provider API key)",
        "base-url": "<url> (Provider base URL)",
    }
    application.emit(ApplicationView(
        type="tui.preference.help",
        renderable=text_block(
            f"  • {help_by_command[pref_command]}",
            ACCENT_STYLE,
        ),
    ))
    application.emit(ApplicationView(
        type="tui.preference.invalid",
        renderable=failure_text_block(
            f"{pref_command} invalid: /{pref_command}",
        ),
    ))
    application.emit(ApplicationView(type="tui.gap"))
    return None


async def persist_primary_pref(
    host: "TuiApplicationHost",
    *,
    command_name: typing.Literal[
        "model", "apikey", "base-url", "model-effort"
    ],
    field_name: typing.Literal[
        "model", "apikey", "base_url", "reasoning_effort"
    ],
    field_value: str,
) -> typing.Optional[dict[str, typing.Any]]:
    """把 TUI 偏好命令写入 primary slot，并刷新本地缓存。"""
    application = host.frontend.application

    try:
        saved = await save_primary_pref_field(
            host.settings.config,
            field_name,
            field_value,
        )
        await host.settings.refresh_preferences_if_stale(ttl_sec=0.0)
    except (OSError, TypeError, ValueError) as pref_save_error:
        command = "/effort" if command_name == "model-effort" else f"/{command_name}"
        application.emit(ApplicationView(
            type="tui.command",
            renderable=command_result_block(
                command,
                TextSpan(
                    f"Failed: {type(pref_save_error).__name__}: "
                    f"{pref_save_error}",
                    FAILURE_STYLE,
                ),
            ),
        ))
        application.emit(ApplicationView(type="tui.gap"))
        return None

    saved_primary = saved.get("primary") if isinstance(saved, dict) else {}
    return saved_primary if isinstance(saved_primary, dict) else {}


async def choose_model_effort(
    runtime: "MenuSelectionPort",
    current_effort: str,
    *,
    route: str,
) -> str | None:
    """选择推理偏好，并区分本地设置与模型请求实际发送的参数。"""
    current = normalize_reasoning_effort(current_effort)
    return await runtime.select_menu(MenuRequest(
        title="Update Reasoning Effort",
        view_id="model:effort",
        status=(
            "The current Chat Completions adapter omits this setting from requests."
            if route == "chat_completions"
            else "Choose the reasoning effort used by the primary model."
        ),
        help_text="",
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
        options=tuple(
            MenuOption(
                value=value,
                label=label,
                detail=detail,
                is_current=value == current,
            )
            for value, label, detail in MODEL_EFFORT_OPTIONS
        ),
        selected=_default_effort_index(current),
    ))


async def choose_provider(
    runtime: "MenuSelectionPort",
    session: ConfigSession
) -> str | None:
    """从当前配置中选择一个 Provider Profile。"""
    raw = session.store.read_raw()
    providers = raw.get("model_providers") if isinstance(raw, dict) else {}
    profiles = providers if isinstance(providers, dict) else {}

    if not profiles:
        return None

    primary = config_to_preferences(session.load()).get("primary") or {}
    active = str(primary.get("provider") or "")
    ids = [key for key, value in profiles.items() if isinstance(value, dict)]
    selected = ids.index(active) if active in ids else 0

    return await runtime.select_menu(MenuRequest(
        title="Update Model Provider",
        view_id="model:provider",
        status="Choose the provider used by the primary model.",
        help_text="",
        footer_hint=STANDARD_MENU_FOOTER_HINT,
        description_layout=MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW,
        options=tuple(
            MenuOption(
                value=profile_id,
                label=str(profile.get("name") or profile_id),
                detail=_provider_detail(profile),
                is_current=profile_id == active,
            )
            for profile_id, profile in profiles.items()
            if isinstance(profile, dict)
        ),
        selected=selected,
    ))


async def save_active_provider(
    session: ConfigSession,
    provider_id: str
) -> dict[str, typing.Any]:
    """持久化当前 Provider Profile 并返回运行时偏好。"""
    normalized = str(provider_id or "").strip()
    raw = session.store.read_raw()
    providers = raw.get("model_providers") if isinstance(raw, dict) else {}
    profile = providers.get(normalized) if isinstance(providers, dict) else None

    if not isinstance(profile, dict):
        raise ValueError(f"provider does not exist: {normalized}")
    if not str(profile.get("model") or "").strip():
        raise ValueError(f"provider is incomplete: {normalized}")

    config = session.update_user({("model_provider",): normalized})
    return config_to_preferences(config)


def _provider_detail(profile: dict[str, typing.Any]) -> str:
    """生成 Provider 菜单项的单行摘要。"""
    kind = str(profile.get("kind") or "unknown")
    model = str(profile.get("model") or "(incomplete)")
    route = str(profile.get("route") or "")
    return " · ".join(value for value in (kind, model, route) if value)


def render_model_effort_status(
    application: ApplicationSink,
    effort: typing.Any
) -> None:
    """展示当前模型推理强度。"""
    application.emit(ApplicationView(
        type="tui.model_effort",
        renderable=reasoning_effort_changed_status_block(effort),
    ))
    application.emit(ApplicationView(type="tui.gap"))


def provider_changed_status_block(
    name: typing.Any,
    kind: typing.Any,
    model: typing.Any
) -> FragmentBlock:
    """生成 Provider 切换成功后的状态行。"""
    provider_name = str(name or "").strip() or "(unknown)"
    provider_kind = str(kind or "unknown").strip()
    provider_model = str(model or "(incomplete)").strip()

    return fragment_block(
        TextSpan("• ", BODY_STYLE),
        TextSpan("Provider changed to ", BRIGHT_STYLE),
        TextSpan(provider_name, BRIGHT_STYLE),
        TextSpan(
            f" · {provider_kind}/{provider_model}",
            MUTED_STYLE,
        ),
    )


def reasoning_effort_changed_status_block(effort: typing.Any) -> FragmentBlock:
    """生成推理强度切换成功后的状态行。"""
    normalized = normalize_reasoning_effort(effort)
    return fragment_block(
        TextSpan("• ", BODY_STYLE),
        TextSpan("Reasoning effort preference set to ", BRIGHT_STYLE),
        TextSpan(normalized, BRIGHT_STYLE),
    )


def model_changed_status_block(
    model: typing.Any,
    effort: typing.Any,
) -> FragmentBlock:
    """生成模型切换成功后的状态行。"""
    model_name = str(model or "").strip() or "(empty)"
    normalized_effort = normalize_reasoning_effort(effort)
    return fragment_block(
        TextSpan("• ", BODY_STYLE),
        TextSpan("Model changed to ", BRIGHT_STYLE),
        TextSpan(f"{model_name} {normalized_effort}", BRIGHT_STYLE),
    )


def _default_effort_index(current_effort: str) -> int:
    """返回当前推理强度对应的菜单位置。"""
    for index, (value, _label, _detail) in enumerate(MODEL_EFFORT_OPTIONS):
        if value == current_effort:
            return index
    for index, (value, _label, _detail) in enumerate(MODEL_EFFORT_OPTIONS):
        if value == DEFAULT_REASONING_EFFORT:
            return index

    return 0


if __name__ == '__main__':
    pass
