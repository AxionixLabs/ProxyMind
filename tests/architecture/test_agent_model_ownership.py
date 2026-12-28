# -*- coding: utf-8 -*-

"""审计 Agent 应用值对象、状态和持久化模型的唯一所有权。"""


import ast
from pathlib import Path

from tests.architecture.source_inventory import (
    LEGACY_APP,
    LEGACY_CORE,
    PROJECT_ROOT,
    all_python_sources as _all_python_sources,
    forbidden_imports as _forbidden_imports,
    parsed_source as _parsed_source,
)


def test_hook_models_have_application_ownership() -> None:
    """确保 Hook 运行值对象不再由 runtime 目录持有。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "hooks" / "models.py"
    assert not legacy_path.is_file(), "legacy hook model source still exists"

    legacy_modules = {f"{LEGACY_APP}.runtime.hooks.models"}
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, (
        "legacy hook model imports remain:\n" + "\n".join(violations)
    )

    application_path = PROJECT_ROOT / "agent" / "application" / "hooks" / "models.py"
    tree = ast.parse(
        application_path.read_text(encoding="utf-8-sig"),
        filename=str(application_path),
    )
    forbidden = {"infrastructure", LEGACY_APP, LEGACY_CORE, "observability"}
    application_violations: list[str] = []
    for node in ast.walk(tree):
        modules: tuple[str, ...] = ()
        if isinstance(node, ast.Import):
            modules = tuple(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules = (node.module or "",)
        for module in modules:
            if module.partition(".")[0] in forbidden:
                application_violations.append(
                    f"{application_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                )

    assert not application_violations, (
        "hook application models cross their boundary:\n"
        + "\n".join(application_violations)
    )


def test_hook_protocol_has_application_ownership() -> None:
    """确保 Hook stdin/stdout schema 不再由 runtime 目录持有。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "hooks" / "protocol.py"
    assert not legacy_path.is_file(), "legacy hook protocol source still exists"

    legacy_modules = {f"{LEGACY_APP}.runtime.hooks.protocol"}
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, (
        "legacy hook protocol imports remain:\n" + "\n".join(violations)
    )

    application_path = PROJECT_ROOT / "agent" / "application" / "hooks" / "protocol.py"
    tree = ast.parse(
        application_path.read_text(encoding="utf-8-sig"),
        filename=str(application_path),
    )
    forbidden = {"infrastructure", LEGACY_APP, LEGACY_CORE, "observability"}
    application_violations: list[str] = []
    for node in ast.walk(tree):
        modules: tuple[str, ...] = ()
        if isinstance(node, ast.Import):
            modules = tuple(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules = (node.module or "",)
        for module in modules:
            if module.partition(".")[0] in forbidden:
                application_violations.append(
                    f"{application_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                )

    assert not application_violations, (
        "hook application protocol crosses its boundary:\n"
        + "\n".join(application_violations)
    )


def test_hook_catalog_has_application_ownership() -> None:
    """确保 Hook 管理目录值对象不再由 runtime 目录持有。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "hooks" / "catalog.py"
    assert not legacy_path.is_file(), "legacy hook catalog source still exists"

    legacy_modules = {f"{LEGACY_APP}.runtime.hooks.catalog"}
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, (
        "legacy hook catalog imports remain:\n" + "\n".join(violations)
    )

    application_path = PROJECT_ROOT / "agent" / "application" / "hooks" / "catalog.py"
    tree = ast.parse(
        application_path.read_text(encoding="utf-8-sig"),
        filename=str(application_path),
    )
    forbidden = {"infrastructure", LEGACY_APP, LEGACY_CORE, "observability"}
    application_violations: list[str] = []
    for node in ast.walk(tree):
        modules: tuple[str, ...] = ()
        if isinstance(node, ast.Import):
            modules = tuple(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules = (node.module or "",)
        for module in modules:
            if module.partition(".")[0] in forbidden:
                application_violations.append(
                    f"{application_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                )

    assert not application_violations, (
        "hook application catalog crosses its boundary:\n"
        + "\n".join(application_violations)
    )
    assert application_path.is_file(), "application hook catalog source is missing"


def test_hook_matching_belongs_to_domain() -> None:
    """确保 Hook 匹配规则归入 domain 且不反向依赖 application。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "hooks" / "matching.py"
    assert not legacy_path.is_file(), "legacy hook matching source still exists"

    legacy_modules = {f"{LEGACY_APP}.runtime.hooks.matching"}
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, (
        "legacy hook matching imports remain:\n" + "\n".join(violations)
    )

    domain_path = PROJECT_ROOT / "agent" / "domain" / "hook_matching.py"
    tree = ast.parse(
        domain_path.read_text(encoding="utf-8-sig"),
        filename=str(domain_path),
    )
    forbidden = {"agent.application", "infrastructure", LEGACY_APP, LEGACY_CORE}
    domain_violations: list[str] = []
    for node in ast.walk(tree):
        modules: tuple[str, ...] = ()
        if isinstance(node, ast.Import):
            modules = tuple(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules = (node.module or "",)
        for module in modules:
            if module == "agent.application" or module.startswith("agent.application."):
                domain_violations.append(
                    f"{domain_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                )
            elif module.partition(".")[0] in {"infrastructure", LEGACY_APP, LEGACY_CORE}:
                domain_violations.append(
                    f"{domain_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                )

    assert not domain_violations, (
        "hook domain matching crosses its boundary:\n"
        + "\n".join(domain_violations)
    )
    assert domain_path.is_file(), "domain hook matching source is missing"


def test_hook_output_and_events_have_application_ownership() -> None:
    """确保 Hook 输出归一化和事件目录不再由 runtime 持有。"""
    legacy_modules = {
        f"{LEGACY_APP}.runtime.hooks.effects",
        f"{LEGACY_APP}.runtime.hooks.events",
    }
    for legacy_name in legacy_modules:
        legacy_path = PROJECT_ROOT / Path(*legacy_name.split("."))
        assert not legacy_path.with_suffix(".py").is_file(), (
            f"legacy Hook module still exists: {legacy_name}"
        )

    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, (
        "legacy Hook output/event imports remain:\n" + "\n".join(violations)
    )

    forbidden = {"infrastructure", LEGACY_APP, LEGACY_CORE, "observability"}
    for relative_path in ("hooks/output.py", "hooks/events.py"):
        application_path = PROJECT_ROOT / "agent" / "application" / relative_path
        tree = ast.parse(
            application_path.read_text(encoding="utf-8-sig"),
            filename=str(application_path),
        )
        application_violations: list[str] = []
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module.partition(".")[0] in forbidden:
                    application_violations.append(
                        f"{application_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

        assert not application_violations, (
            f"Hook application module crosses its boundary: {relative_path}\n"
            + "\n".join(application_violations)
        )


def test_hook_result_projection_has_application_ownership() -> None:
    """确保后置 Hook 工具结果投影不再由 runtime 持有。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "hooks" / "results.py"
    assert not legacy_path.is_file(), "legacy Hook result projection still exists"

    legacy_modules = {f"{LEGACY_APP}.runtime.hooks.results"}
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, (
        "legacy Hook result projection imports remain:\n"
        + "\n".join(violations)
    )

    application_path = PROJECT_ROOT / "agent" / "application" / "hooks" / "result.py"
    tree = ast.parse(
        application_path.read_text(encoding="utf-8-sig"),
        filename=str(application_path),
    )
    forbidden = {"infrastructure", LEGACY_APP, LEGACY_CORE, "observability"}
    application_violations: list[str] = []
    for node in ast.walk(tree):
        modules: tuple[str, ...] = ()
        if isinstance(node, ast.Import):
            modules = tuple(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules = (node.module or "",)
        for module in modules:
            if module.partition(".")[0] in forbidden:
                application_violations.append(
                    f"{application_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                )

    assert not application_violations, (
        "Hook application result projection crosses its boundary:\n"
        + "\n".join(application_violations)
    )


def test_tool_mode_policy_belongs_to_domain() -> None:
    """确保工具可见性策略归入 domain 且不反向依赖 runtime。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "tools" / "mode_policy.py"
    assert not legacy_path.is_file(), "legacy tool mode policy source still exists"
    presentation_policy_path = (
        PROJECT_ROOT / LEGACY_APP / "presentation" / "tool_policy.py"
    )
    assert not presentation_policy_path.is_file(), (
        "legacy presentation tool policy source still exists"
    )

    legacy_modules = {
        f"{LEGACY_APP}.runtime.tools.mode_policy",
        f"{LEGACY_APP}.presentation.tool_policy",
    }
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, (
        "legacy tool mode policy imports remain:\n" + "\n".join(violations)
    )

    domain_path = PROJECT_ROOT / "agent" / "domain" / "tool_policy.py"
    tree = ast.parse(
        domain_path.read_text(encoding="utf-8-sig"),
        filename=str(domain_path),
    )
    domain_violations: list[str] = []
    forbidden_roots = {"infrastructure", LEGACY_APP, LEGACY_CORE, "observability"}
    for node in ast.walk(tree):
        modules: tuple[str, ...] = ()
        if isinstance(node, ast.Import):
            modules = tuple(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules = (node.module or "",)
        for module in modules:
            if module == "agent.application" or module.startswith("agent.application."):
                domain_violations.append(
                    f"{domain_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                )
            elif module.partition(".")[0] in forbidden_roots:
                domain_violations.append(
                    f"{domain_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                )

    assert not domain_violations, (
        "tool mode policy crosses its domain boundary:\n"
        + "\n".join(domain_violations)
    )


def test_turn_result_and_session_identity_boundaries_are_explicit() -> None:
    """确保运行结果、会话身份和空闲计时器不再由 runtime support 持有。"""
    legacy_paths = (
        PROJECT_ROOT / LEGACY_APP / "runtime" / "turns" / "result.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "turns" / "stream_outcome.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "support" / "session_identity.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "support" / "idle_status.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "support" / "rwlock.py",
    )
    assert not any(path.is_file() for path in legacy_paths), (
        "legacy turn/support sources still exist: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_paths
            if path.is_file()
        )
    )

    legacy_modules = {
        f"{LEGACY_APP}.runtime.turns.result",
        f"{LEGACY_APP}.runtime.turns.stream_outcome",
        f"{LEGACY_APP}.runtime.support.session_identity",
        f"{LEGACY_APP}.runtime.support.idle_status",
        f"{LEGACY_APP}.runtime.support.rwlock",
        "agent.harness.execution.idle_status",
    }
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy turn/support imports remain:\n" + "\n".join(violations)

    for relative_path in (
        "turns/run_result.py",
        "config/session_identity.py",
    ):
        application_path = PROJECT_ROOT / "agent" / "application" / relative_path
        assert application_path.is_file(), (
            f"application source is missing: {relative_path}"
        )
        tree = ast.parse(
            application_path.read_text(encoding="utf-8-sig"),
            filename=str(application_path),
        )
        forbidden = {
            "infrastructure",
            LEGACY_APP,
            LEGACY_CORE,
            "observability",
            "protocol",
        }
        application_violations: list[str] = []
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module.partition(".")[0] in forbidden:
                    application_violations.append(
                        f"{application_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )
        assert not application_violations, (
            f"application turn module crosses its boundary: {relative_path}\n"
            + "\n".join(application_violations)
        )

    old_platform_path = (
        PROJECT_ROOT / "infrastructure" / "platform" / "idle_status.py"
    )
    idle_status_path = (
        PROJECT_ROOT / "agent" / "harness" / "execution" / "idle_status.py"
    )
    assert not old_platform_path.is_file(), "platform idle status source remains"
    assert not idle_status_path.is_file(), "obsolete Harness idle status remains"
    execution_violations = _forbidden_imports(
        "agent/harness/execution",
        {"backend", "engine", "frontends", "infrastructure", LEGACY_APP, LEGACY_CORE, "server"},
    )
    assert not execution_violations, (
        "Harness execution crosses its boundary:\n"
        + "\n".join(execution_violations)
    )


def test_runtime_support_responsibilities_have_explicit_owners() -> None:
    """确保会话、TUI 剪贴板和错误展示不再由 runtime support 混合持有。"""
    legacy_paths = (
        PROJECT_ROOT / LEGACY_APP / "runtime" / "support" / "conversation.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "support" / "clipboard.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "support" / "session_policy.py",
    )
    assert not any(path.is_file() for path in legacy_paths), (
        "legacy runtime support sources still exist: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_paths
            if path.is_file()
        )
    )

    target_paths = (
        PROJECT_ROOT / "agent" / "harness" / "sessions" / "conversation.py",
        PROJECT_ROOT / "frontends" / "tui" / "adapters" / "clipboard.py",
        PROJECT_ROOT / "agent" / "application" / "turns" / "lifecycle.py",
    )
    assert all(path.is_file() for path in target_paths), (
        "explicit runtime support owners are missing: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in target_paths
            if not path.is_file()
        )
    )

    legacy_modules = {
        f"{LEGACY_APP}.runtime.support.conversation",
        f"{LEGACY_APP}.runtime.support.clipboard",
        f"{LEGACY_APP}.runtime.support.session_policy",
    }
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy runtime support imports remain:\n" + "\n".join(violations)

    mcp_errors = PROJECT_ROOT / "infrastructure" / "mcp" / "errors.py"
    mcp_tree = ast.parse(mcp_errors.read_text(encoding="utf-8-sig"), filename=str(mcp_errors))
    mcp_functions = {
        node.name
        for node in mcp_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert "is_transport_close_exception" in mcp_functions

    session_violations = _forbidden_imports(
        "agent/harness/sessions",
        {"engine", "frontends", "infrastructure", LEGACY_APP, LEGACY_CORE, "server"},
    )
    assert not session_violations, (
        "Harness session state crosses its boundary:\n"
        + "\n".join(session_violations)
    )

    exception_violations = _forbidden_imports(
        "agent/application/turns",
        {"engine", "frontends", "infrastructure", LEGACY_APP, LEGACY_CORE, "server"},
    )
    assert not exception_violations, (
        "application Turn support crosses its boundary:\n"
        + "\n".join(exception_violations)
    )


def test_compaction_result_and_runtime_orchestration_have_separate_owners() -> None:
    """确保压缩结果契约与运行时编排不再混在旧 conversation 模块。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "conversation.py"
    legacy_runtime_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "compaction.py"
    assert not legacy_path.is_file(), "legacy runtime conversation module still exists"
    assert not legacy_runtime_path.is_file(), "legacy runtime compaction module still exists"

    runtime_path = PROJECT_ROOT / "agent" / "harness" / "execution" / "compaction.py"
    adapter_path = PROJECT_ROOT / "agent" / "adapters" / "protocol" / "native.py"
    ports_path = PROJECT_ROOT / "agent" / "ports" / "compaction.py"
    result_path = PROJECT_ROOT / "agent" / "application" / "turns" / "compact_result.py"
    assert runtime_path.is_file(), "Harness compaction orchestration is missing"
    assert adapter_path.is_file(), "native compaction adapter is missing"
    assert not adapter_path.with_name("compaction.py").exists()
    assert any(isinstance(node, ast.ClassDef) and node.name == "NativeCompaction"
               for node in _parsed_source(adapter_path).body)
    assert ports_path.is_file(), "compaction ports are missing"
    assert result_path.is_file(), "application compact result contract is missing"

    legacy_modules = {f"{LEGACY_APP}.runtime.conversation"}
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy compaction imports remain:\n" + "\n".join(violations)

    result_tree = ast.parse(result_path.read_text(encoding="utf-8-sig"), filename=str(result_path))
    result_classes = {
        node.name
        for node in result_tree.body
        if isinstance(node, ast.ClassDef)
    }
    assert result_classes == {"CompactEvent", "CompactResult"}

    runtime_tree = ast.parse(runtime_path.read_text(encoding="utf-8-sig"), filename=str(runtime_path))
    runtime_classes = {
        node.name
        for node in runtime_tree.body
        if isinstance(node, ast.ClassDef)
    }
    assert "CompactResult" not in runtime_classes
    runtime_source = runtime_path.read_text(encoding="utf-8-sig")
    assert "protocol." not in runtime_source
    assert LEGACY_APP not in runtime_source
    assert "infrastructure" not in runtime_source

    adapter_source = adapter_path.read_text(encoding="utf-8-sig")
    assert LEGACY_APP not in adapter_source
    assert "infrastructure" not in adapter_source


def test_execution_context_contracts_are_owned_by_agent_application() -> None:
    """确保 Agent、Turn 和工具调用上下文不再由旧运行时层持有。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "execution.py"
    target_path = PROJECT_ROOT / "agent" / "application" / "turns" / "context.py"
    assert not legacy_path.is_file(), "legacy runtime execution module still exists"
    assert target_path.is_file(), "application execution contract is missing"

    legacy_modules = {f"{LEGACY_APP}.runtime.execution"}
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy execution imports remain:\n" + "\n".join(violations)

    tree = ast.parse(target_path.read_text(encoding="utf-8-sig"), filename=str(target_path))
    classes = {
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }
    assert classes == {"AgentContext", "TurnContext", "ToolInvocation"}
    violations = []
    forbidden_roots = {"infrastructure", LEGACY_APP, LEGACY_CORE, "observability", "server"}
    for node in ast.walk(tree):
        modules: tuple[str, ...] = ()
        if isinstance(node, ast.Import):
            modules = tuple(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules = (node.module or "",)
        for module in modules:
            if module.partition(".")[0] in forbidden_roots:
                violations.append(f"{target_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}")
    assert not violations, "application execution crosses its boundary:\n" + "\n".join(violations)


def test_session_identity_validation_is_owned_by_protocol_schema() -> None:
    """确保 cid/sid 格式校验由协议 schema 统一拥有。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "history" / "ids.py"
    target_path = PROJECT_ROOT / "protocol" / "schema" / "identifiers.py"
    assert not legacy_path.is_file(), "legacy history identity module still exists"
    assert target_path.is_file(), "protocol identity schema is missing"

    legacy_modules = {f"{LEGACY_APP}.history.ids"}
    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module in legacy_modules:
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )
    assert not violations, "legacy history identity imports remain:\n" + "\n".join(violations)

    tree = ast.parse(target_path.read_text(encoding="utf-8-sig"), filename=str(target_path))
    definitions = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    assert {"valid_session_ids"}.issubset(definitions)
    assert {"CID_RE", "SID_RE"}.issubset(
        node.targets[0].id
        for node in tree.body
        if isinstance(node, ast.Assign)
        and node.targets
        and isinstance(node.targets[0], ast.Name)
    )


def test_transcript_sink_port_is_owned_by_agent_ports() -> None:
    """确保 Transcript 写入端口不再由历史文件实现包拥有。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "history" / "contracts.py"
    target_path = PROJECT_ROOT / "agent" / "ports" / "transcript.py"
    assert not legacy_path.is_file(), "legacy history contract module still exists"
    assert target_path.is_file(), "agent transcript port is missing"

    target_source = target_path.read_text(encoding="utf-8-sig")
    assert "class TranscriptSink" in target_source
    assert "class TranscriptLifecyclePort" in target_source
    assert "class TranscriptSessionPort" in target_source
    finalizer_source = (
        PROJECT_ROOT / "agent" / "adapters" / "protocol" / "native.py"
    ).read_text(encoding="utf-8-sig")
    assert "TranscriptSink" in finalizer_source
    assert "record_turn_finished(" in finalizer_source
    assert "typing.cast" not in finalizer_source

    tree = ast.parse(target_source, filename=str(target_path))
    forbidden: list[str] = []
    for node in ast.walk(tree):
        modules: tuple[str, ...] = ()
        if isinstance(node, ast.Import):
            modules = tuple(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules = (node.module or "",)
        forbidden.extend(
            f"{target_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
            for module in modules
            if module.partition(".")[0] in {
                LEGACY_APP,
                LEGACY_CORE,
                "engine",
                "infrastructure",
                "server",
            }
        )
    assert not forbidden, "transcript port imports legacy or infrastructure code:\n" + "\n".join(
        forbidden
    )

    legacy_imports: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            if any(
                module == f"{LEGACY_APP}.history.contracts"
                or module.startswith(f"{LEGACY_APP}.history.contracts.")
                for module in modules
            ):
                legacy_imports.append(
                    f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}"
                )
    assert not legacy_imports, "legacy Transcript port imports remain:\n" + "\n".join(
        legacy_imports
    )


def test_kernel_owns_child_execution_and_mailbox() -> None:
    """宿主保留只读投影和历史删除索引，不再装配执行树。"""
    root = PROJECT_ROOT / "agent"
    for name in (
        "domain/agents.py", "ports/subagents.py", "ports/agent_messages.py",
        "harness/execution/subagent_runner.py", "harness/execution/subagent_submission.py",
        "stores/agents/mailbox.py", "application/agents/thread.py", "application/agents/messages.py",
    ):
        assert not (root / name).exists()
    for directory in ("harness/agents", "adapters/agents"):
        assert not list((root / directory).glob("*.py"))
    for module, expected in (
        ("application/agents/views.py", {"AgentSnapshot"}),
        ("stores/agents/graph.py", {"HistoricalAgentIndex"}),
        ("adapters/protocol/native_agents.py", {"NativeAgents"}),
    ):
        tree = ast.parse((root / module).read_text(encoding="utf-8"))
        assert {node.name for node in tree.body if isinstance(node, ast.ClassDef)} == expected
    index = (root / "stores/agents/graph.py").read_text(encoding="utf-8")
    assert "CREATE TABLE" not in index
    assert "INSERT INTO" not in index


def test_hook_execution_context_is_owned_by_application() -> None:
    """确保 Hook 输入上下文和执行作用域分别归 application 与 Harness。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "hooks" / "scope.py"
    scope_path = PROJECT_ROOT / "agent" / "harness" / "hooks" / "scope.py"
    target_path = PROJECT_ROOT / "agent" / "application" / "hooks" / "context.py"
    assert not legacy_path.is_file(), "legacy runtime hook scope still exists"
    assert scope_path.is_file(), "Harness hook scope is missing"
    assert target_path.is_file(), "application hook context is missing"

    scope_tree = ast.parse(scope_path.read_text(encoding="utf-8-sig"), filename=str(scope_path))
    scope_classes = {
        node.name
        for node in scope_tree.body
        if isinstance(node, ast.ClassDef)
    }
    assert "HookExecutionContext" not in scope_classes
    assert "HookExecutionScope" in scope_classes

    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level != 0:
                continue
            if node.module != f"{LEGACY_APP}.runtime.hooks.scope":
                continue
            if node.names:
                violations.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}")
    assert not violations, "legacy HookExecutionScope imports remain:\n" + "\n".join(violations)

    target_tree = ast.parse(target_path.read_text(encoding="utf-8-sig"), filename=str(target_path))
    target_classes = {
        node.name
        for node in target_tree.body
        if isinstance(node, ast.ClassDef)
    }
    assert target_classes == {"HookExecutionContext"}

    target_violations: list[str] = []
    for node in ast.walk(target_tree):
        modules: tuple[str, ...] = ()
        if isinstance(node, ast.Import):
            modules = tuple(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            modules = (node.module or "",)
        for module in modules:
            if module.partition(".")[0] in {LEGACY_APP, LEGACY_CORE, "engine", "server", "infrastructure"}:
                target_violations.append(
                    f"{target_path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                )
    assert not target_violations, "application hook context crosses its boundary:\n" + "\n".join(target_violations)
