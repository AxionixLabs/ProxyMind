# -*- coding: utf-8 -*-

"""审计 Agent 应用值对象、状态和持久化模型的唯一所有权。"""


import ast

from tests.architecture.source_inventory import (
    LEGACY_APP,
    LEGACY_CORE,
    PROJECT_ROOT,
    all_python_sources as _all_python_sources,
    forbidden_imports as _forbidden_imports,
    parsed_source as _parsed_source,
)


def test_host_has_no_hook_dispatch_or_shell_execution() -> None:
    """宿主应用层只定义管理目录，执行和输出语义由内核定义。"""
    for folder, names in (
        ("application/hooks", {"catalog", "__init__"}),
        ("harness/hooks", {"registry", "__init__"}),
    ):
        root = PROJECT_ROOT / "agent" / folder
        assert {path.stem for path in root.glob("*.py")} == names
        for path in root.glob("*.py"):
            source = path.read_text(encoding="utf-8")
            assert "subprocess" not in source
            assert "async def dispatch" not in source
            assert "async def execute" not in source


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


def test_hook_matching_is_owned_by_the_kernel() -> None:
    """宿主只解析声明及信任状态，匹配规则在内核执行。"""
    assert not (PROJECT_ROOT / LEGACY_APP / "runtime" / "hooks" / "matching.py").exists()
    assert not (PROJECT_ROOT / "agent" / "domain" / "hook_matching.py").exists()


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
    assert not any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        for node in tree.body
    ), "tool mode constants must not own tool registration, filtering or dispatch"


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
    assert {"summarize_exception", "redact_external_text"} <= mcp_functions
    assert not mcp_functions.intersection({"is_transport_close_exception", "exception_type_name"})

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
    adapter_path = PROJECT_ROOT / "agent" / "adapters" / "protocol" / "native_compaction.py"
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
    assert classes == {"AgentContext", "TurnContext"}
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
