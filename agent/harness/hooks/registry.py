# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from dataclasses import dataclass
from pathlib import Path

from agent.application.hooks.catalog import (
    HookCatalogEntry,
    HookCatalogSnapshot,
    HookEventSummary,
)
from agent.domain.hook_trust import (
    HookTrustState,
    hook_needs_review,
    resolve_hook_state,
)
from agent.domain.hooks import (
    CommandHookHandlerConfig,
    HOOK_EVENT_CONFIG_SPECS,
    HOOK_EVENT_NAMES,
    HookDefinitionConfig,
    HookStateTable,
    McpToolHookHandlerConfig,
)
from observability import observe


@dataclass(frozen=True, slots=True)
class _ResolvedHook:
    """保存一次信任解析得到的 Hook 激活状态。"""
    definition: HookDefinitionConfig
    trust_state: HookTrustState
    enabled: bool
    active: bool


class HookRegistry:
    """为交互界面和内核配置生成同一份信任快照。"""

    def __init__(self, *, bypass_hook_trust: bool = False) -> None:
        """冻结本次启动的显式信任选项。"""
        self._bypass_hook_trust = bool(bypass_hook_trust)

        self._observed_warnings: set[str] = set()

    @staticmethod
    def _catalog_entry(
        item: _ResolvedHook,
        *,
        display_order: int
    ) -> HookCatalogEntry:
        """把解析结果转换为管理视图条目。"""
        definition = item.definition
        event_spec = HOOK_EVENT_CONFIG_SPECS[definition.event]

        return HookCatalogEntry(
            key=definition.key,
            event=definition.event,
            handler_type=definition.handler.type,
            command=(
                definition.handler.command
                if isinstance(definition.handler, CommandHookHandlerConfig)
                else None
            ),
            command_windows=(
                definition.handler.command_windows
                if isinstance(definition.handler, CommandHookHandlerConfig)
                else None
            ),
            status_message=definition.handler.status_message,
            mcp_server=(
                definition.handler.server
                if isinstance(definition.handler, McpToolHookHandlerConfig)
                else None
            ),
            mcp_tool=(
                definition.handler.tool
                if isinstance(definition.handler, McpToolHookHandlerConfig)
                else None
            ),
            matcher=definition.matcher,
            matcher_subject=event_spec.matcher_subject,
            timeout_sec=definition.handler.timeout_sec,
            run_async=definition.handler.run_async,
            additional_context_limit=(
                definition.handler.additional_context_limit
            ),
            source_scope=definition.source_scope,
            source_path=definition.source_path,
            trust_policy=definition.trust_policy,
            trust_state=item.trust_state,
            enabled=item.enabled,
            active=item.active,
            content_hash=definition.content_hash,
            display_order=display_order,
        )

    def _observe_warnings(self, warnings: tuple[str, ...]) -> None:
        """记录当前进程中尚未报告过的 discovery warning。"""
        for warning in warnings:
            if warning in self._observed_warnings:
                continue
            self._observed_warnings.add(warning)
            observe(
                "hook.discovery.warning",
                level="WARNING",
                warning=warning,
            )

    def _resolve(
        self,
        definitions: typing.Iterable[HookDefinitionConfig],
        hook_states: HookStateTable
    ) -> tuple[_ResolvedHook, ...]:
        """统一解析 Hook 信任和激活状态。"""
        resolved: list[_ResolvedHook] = []

        for definition in definitions:
            state = resolve_hook_state(definition, hook_states)
            resolved.append(_ResolvedHook(
                definition=definition,
                trust_state=state.trust_state,
                enabled=state.enabled,
                active=(
                    state.active
                    or (self._bypass_hook_trust and state.enabled)
                ),
            ))

        return tuple(resolved)

    def startup_warnings(
        self,
        definitions: typing.Iterable[HookDefinitionConfig],
        *,
        hook_states: HookStateTable | None = None,
        warnings: typing.Iterable[str] = (),
    ) -> tuple[str, ...]:
        """记录并返回 Hook 配置发现阶段产生的启动告警。"""
        result = tuple(warnings)
        self._observe_warnings(result)
        return result

    def inspect(
        self,
        definitions: typing.Iterable[HookDefinitionConfig],
        *,
        hook_states: HookStateTable | None = None,
        warnings: typing.Iterable[str] = (),
        workspace: Path
    ) -> HookCatalogSnapshot:
        """返回指定工作区的 Hook 管理快照。"""
        resolved = self._resolve(definitions, hook_states or {})
        warning_items = tuple(warnings)

        self._observe_warnings(warning_items)

        hooks = tuple(
            self._catalog_entry(item, display_order=display_order)
            for display_order, item in enumerate(resolved)
        )

        events = tuple(
            HookEventSummary(
                event=event,
                description=spec.description,
                matcher_subject=spec.matcher_subject,
                control_policy=spec.control_policy,
                installed_count=sum(
                    item.definition.event == event
                    for item in resolved
                ),
                active_count=sum(
                    item.definition.event == event and item.active
                    for item in resolved
                ),
                review_count=sum(
                    item.definition.event == event
                    and hook_needs_review(item.trust_state)
                    for item in resolved
                ),
            )
            for event in HOOK_EVENT_NAMES
            for spec in (HOOK_EVENT_CONFIG_SPECS[event],)
        )

        return HookCatalogSnapshot(
            workspace=str(Path(workspace).expanduser().resolve()),
            installed_count=len(hooks),
            active_count=sum(item.active for item in resolved),
            events=events,
            hooks=hooks,
            warnings=warning_items,
        )


if __name__ == '__main__':
    pass
