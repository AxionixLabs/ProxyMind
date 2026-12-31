# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import time
import typing
from copy import deepcopy
from pathlib import Path

from agent.domain.policies import (
    PermissionSettings,
    permission_label
)
from frontends.interaction import PromptContext
from infrastructure.config.preferences import apply_primary_model_override
from agent.application.config.skills import SkillSelection
from ..core.runtime import (
    TuiRuntime,
    require_tui_runtime
)
from ..features.context import (
    WORKSPACE_LABEL_REFRESH,
    exec_status_display_label,
    normalize_reasoning_effort,
    split_exec_snapshot_by_origin,
    primary_model_from_config,
    primary_model_prompt_label,
    workspace_display_label
)

if typing.TYPE_CHECKING:
    from ..application import (
        ResumeApplicationHost,
        TuiApplicationHost,
    )


class TuiSessionState(object):
    """持有长期 TUI 会话中的模型、权限和工作区状态。"""

    def __init__(
        self,
        *,
        pref_config: dict[str, typing.Any],
        model: str,
        workspace_label: str,
        model_override: str | None = None,
        permissions: PermissionSettings,
        remote: bool = False,
    ) -> None:
        self.pref_config = pref_config
        self.model = model
        self.model_override = model_override
        self.reasoning_effort_override: str | None = None
        self.workspace_label = workspace_label
        self.permissions = permissions
        self.remote = remote
        self.recovery_retryable = True

        self._pending_prompt_extras: dict[str, typing.Any] | None = None

        self.workspace_refreshed_at = time.monotonic()

    @classmethod
    def create(
        cls,
        host: "TuiApplicationHost",
        runtime: TuiRuntime,
        *,
        model_override: str | None = None
    ) -> "TuiSessionState":
        """根据控制器缓存和已预载的运行时上下文创建会话状态。"""
        remote = runtime.context.remote
        pref_config = {} if remote else apply_primary_model_override(
            host.settings.preference_config(),
            model_override,
        )

        return cls(
            pref_config=pref_config,
            model=primary_model_from_config(pref_config),
            model_override=model_override,
            workspace_label=runtime.context.workspace_label,
            permissions=host.settings.permissions,
            remote=remote,
        )

    def prompt_context(self) -> PromptContext:
        """生成当前输入区和 footer 使用的上下文。"""
        if self.remote:
            return PromptContext(model="", remote=True)
        return PromptContext(
            model=primary_model_prompt_label(self.pref_config, self.model),
            workspace_label=self.workspace_label,
            permissions_label=permission_label(self.permissions),
        )

    def apply_prompt_context(self, runtime: TuiRuntime) -> None:
        """把当前会话上下文同步到 TUI 运行时。"""
        runtime.set_prompt_context(self.prompt_context())

    async def refresh_for_prompt(self, host: "TuiApplicationHost") -> None:
        """在等待用户输入期间刷新偏好和工作区标签。"""
        if self.remote:
            return
        await self.refresh_preferences(host)

        now = time.monotonic()
        if now - self.workspace_refreshed_at < WORKSPACE_LABEL_REFRESH:
            return None

        runtime_workspace_root = Path(host.history_workspace)
        runtime = require_tui_runtime(host.frontend.runtime)
        runtime.input_model.set_workspace_root(runtime_workspace_root)

        self.workspace_label = workspace_display_label(runtime_workspace_root)
        self.workspace_refreshed_at = now

    async def refresh_preferences(
        self,
        host: "TuiApplicationHost",
        *,
        ttl_sec: float | None = None,
    ) -> dict[str, typing.Any]:
        """刷新偏好配置并保持模型字段同步。"""
        if self.remote:
            return {}
        if ttl_sec is None:
            pref_config = await host.settings.fresh_preferences()
        else:
            pref_config = await host.settings.fresh_preferences(
                ttl_sec=ttl_sec,
            )

        self.pref_config = self._apply_runtime_overrides(pref_config)
        self.model = primary_model_from_config(self.pref_config, self.model)

        return self.pref_config

    def merge_primary(
        self,
        saved_primary: dict[str, typing.Any],
        *,
        overrides: dict[str, typing.Any] | None = None,
    ) -> dict[str, typing.Any]:
        """合并持久化后的 primary 配置并更新当前模型。"""
        current = self.pref_config.get("primary")
        primary = dict(current) if isinstance(current, dict) else {}

        primary.update(saved_primary)

        if overrides:
            primary.update(overrides)

        if "model" in saved_primary or (
            overrides is not None and "model" in overrides
        ):
            self.model_override = None
        if (
            "provider" in saved_primary
            or "model" in saved_primary
            or "reasoning_effort" in saved_primary
            or (
                overrides is not None
                and any(
                    field in overrides
                    for field in (
                        "provider",
                        "model",
                        "reasoning_effort",
                    )
                )
            )
        ):
            self.reasoning_effort_override = None

        self.pref_config = dict(self.pref_config)
        self.pref_config["primary"] = primary
        self.model = primary_model_from_config(self.pref_config, self.model)

        return primary

    def override_reasoning_effort(self, effort: str) -> str:
        """把推理强度作为当前 TUI 会话的非持久化覆盖。"""
        normalized = normalize_reasoning_effort(effort)
        self.reasoning_effort_override = normalized
        self.pref_config = self._apply_runtime_overrides(self.pref_config)
        return normalized

    def _apply_runtime_overrides(
        self,
        pref_config: dict[str, typing.Any],
    ) -> dict[str, typing.Any]:
        """把当前会话拥有的模型与推理强度覆盖投影到配置副本。"""
        resolved = apply_primary_model_override(
            pref_config,
            self.model_override,
        )
        effort = self.reasoning_effort_override
        if effort is None:
            return resolved

        result = deepcopy(resolved)
        current = result.get("primary")
        primary = dict(current) if isinstance(current, dict) else {}
        primary["reasoning_effort"] = effort
        result["primary"] = primary
        return result

    def invalidate_workspace(self) -> None:
        """让下一轮输入刷新工作区标签。"""
        self.workspace_refreshed_at = 0.0

    def replace_pending_prompt_extras(
        self,
        extras: typing.Mapping[str, typing.Any]
    ) -> None:
        """保存下一次模型提交使用的结构化扩展输入。"""
        self._pending_prompt_extras = deepcopy(dict(extras))

    def consume_pending_prompt_extras(self) -> dict[str, typing.Any]:
        """取出并清除下一次模型提交的结构化扩展输入。"""
        extras = self._pending_prompt_extras
        self._pending_prompt_extras = None
        return deepcopy(extras) if extras is not None else {}

    def clear_pending_prompt_extras(self) -> None:
        """清除尚未提交的结构化扩展输入。"""
        self._pending_prompt_extras = None


async def preload_tui_prompt_context(host: "ResumeApplicationHost", *, resuming: bool = False) -> None:
    """在主画布显示前加载输入上下文和后台进程状态。"""
    runtime = require_tui_runtime(host.frontend.runtime)
    runtime.bind_context_usage(host.conversation.context_usage, pending=resuming)
    runtime.input_model.file_search.bind(host.file_search)
    if host.environment.remote:
        runtime.input_model.set_skills(())
        runtime.set_prompt_context(PromptContext(model="", remote=True))
        runtime.set_process_status_label("")
        runtime.set_user_shell_status_label("")
        runtime.set_background_shell_status_label("")
        if runtime.directory_trust_active:
            await runtime.finish_directory_trust()
        return

    selection = SkillSelection.parse(host.settings.config.load().get("skills"))
    runtime.input_model.set_skills(selection.selected(await host.skill_catalog()))
    runtime.input_model.set_workspace_root(host.history_workspace)

    pref_result, exec_result = await asyncio.gather(
        host.settings.fresh_preferences(ttl_sec=0.0),
        host.workspace_runtime.coding.running_exec_sessions(),
        return_exceptions=True,
    )

    pref_config = pref_result if isinstance(pref_result, dict) else {}

    runtime_workspace_root = Path(host.history_workspace)
    exec_snapshot = exec_result if isinstance(exec_result, dict) else {}

    runtime.set_prompt_context(PromptContext(
        model=primary_model_prompt_label(pref_config),
        workspace_label=workspace_display_label(runtime_workspace_root),
        permissions_label=permission_label(host.settings.permissions),
    ))
    model_snapshot, user_shell_snapshot = split_exec_snapshot_by_origin(
        exec_snapshot,
    )
    runtime.set_process_status_label(exec_status_display_label(
        model_snapshot,
        line_width=runtime.terminal_width,
    ))
    runtime.set_user_shell_status_label(exec_status_display_label(
        user_shell_snapshot,
    ))
    runtime.set_background_shell_status_label(exec_status_display_label(
        exec_snapshot,
    ))

    if runtime.directory_trust_active:
        await runtime.finish_directory_trust()


if __name__ == '__main__':
    pass
