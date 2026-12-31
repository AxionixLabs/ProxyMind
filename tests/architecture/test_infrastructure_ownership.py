# -*- coding: utf-8 -*-

"""审计基础设施、平台、配置与外部适配器的唯一所有权。"""


import ast

from tests.architecture.source_inventory import (
    LEGACY_APP,
    LEGACY_CORE,
    LEGACY_NOVA,
    PROJECT_ROOT,
    all_python_sources as _all_python_sources,
    forbidden_imports as _forbidden_imports,
    forbidden_module_imports as _forbidden_module_imports,
    parsed_source as _parsed_source,
)


def test_infrastructure_does_not_depend_on_legacy_runtime() -> None:
    """基础设施实现不能重新依赖已进入退役流程的业务包。"""
    violations = _forbidden_imports(
        "infrastructure",
        {"engine", LEGACY_APP, LEGACY_CORE, "server"},
    )

    assert not violations, "infrastructure imports legacy runtime:\n" + (
        "\n".join(violations)
    )


def test_retired_packages_have_no_production_imports() -> None:
    """已退役的历史包不能从生产代码重新进入导入图。"""
    ignored_roots = {
        "backend",
        "schematic",
        "tests",
        "venv",
        "website",
    }
    violations: list[str] = []
    for path in _all_python_sources():
        relative = path.relative_to(PROJECT_ROOT)
        if relative.parts and relative.parts[0] in ignored_roots:
            continue
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if module.partition(".")[0] in {"engine", LEGACY_NOVA}:
                    violations.append(f"{relative}:{node.lineno} -> {module}")

    assert not violations, "production imports retired package:\n" + "\n".join(
        violations
    )


def test_migrated_configuration_modules_have_no_legacy_sources_or_imports() -> None:
    """确保已迁移的配置职责不会回到旧基础包。"""
    legacy_paths = (
        PROJECT_ROOT / LEGACY_CORE / "agent_config.py",
        PROJECT_ROOT / LEGACY_CORE / "feature_config.py",
        PROJECT_ROOT / LEGACY_CORE / "provider_config.py",
    )
    assert not any(path.exists() for path in legacy_paths), (
        "migrated configuration source still exists: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_paths
            if path.exists()
        )
    )

    legacy_modules = {
        f"{LEGACY_CORE}.agent_config",
        f"{LEGACY_CORE}.feature_config",
        f"{LEGACY_CORE}.provider_config",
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
        "legacy configuration imports remain:\n" + "\n".join(violations)
    )


def test_skills_resources_have_no_legacy_package_or_imports() -> None:
    """确保技能资源发现不回到旧基础包。"""
    legacy_root = PROJECT_ROOT / LEGACY_CORE / "skills"
    assert not legacy_root.exists(), "legacy skills package still exists"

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
                if module == f"{LEGACY_CORE}.skills" or module.startswith(f"{LEGACY_CORE}.skills."):
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy skills imports remain:\n" + "\n".join(violations)


def test_project_trust_has_no_legacy_source_or_imports() -> None:
    """确保项目边界信任事实只由配置基础设施解析。"""
    legacy_path = PROJECT_ROOT / LEGACY_CORE / "project_trust.py"
    assert not legacy_path.exists(), "legacy project trust source still exists"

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
                if module == f"{LEGACY_CORE}.project_trust":
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy project trust imports remain:\n" + "\n".join(violations)


def test_permission_policy_has_no_legacy_source_or_imports() -> None:
    """确保权限策略只由 Harness domain 持有。"""
    legacy_path = PROJECT_ROOT / LEGACY_CORE / "permissions.py"
    assert not legacy_path.exists(), "legacy permission policy source still exists"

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
                if module == f"{LEGACY_CORE}.permissions":
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy permission policy imports remain:\n" + "\n".join(violations)


def test_hook_modules_have_no_legacy_sources_or_imports() -> None:
    """确保 Hook domain 和发现基础设施不回到旧基础包。"""
    legacy_paths = (
        PROJECT_ROOT / LEGACY_CORE / "hooks.py",
        PROJECT_ROOT / LEGACY_CORE / "hook_trust.py",
        PROJECT_ROOT / LEGACY_CORE / "hook_discovery.py",
    )
    assert not any(path.exists() for path in legacy_paths), (
        "legacy hook source still exists: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_paths
            if path.exists()
        )
    )

    legacy_modules = {
        f"{LEGACY_CORE}.hooks",
        f"{LEGACY_CORE}.hook_trust",
        f"{LEGACY_CORE}.hook_discovery",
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

    assert not violations, "legacy hook imports remain:\n" + "\n".join(violations)


def test_service_config_has_no_legacy_source_or_imports() -> None:
    """确保服务域名配置不反向依赖旧基础包。"""
    legacy_path = PROJECT_ROOT / LEGACY_CORE / "service_config.py"
    assert not legacy_path.exists(), "legacy service config source still exists"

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
                if module == f"{LEGACY_CORE}.service_config":
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy service config imports remain:\n" + "\n".join(violations)


def test_preference_projection_has_no_legacy_source_or_imports() -> None:
    """确保偏好投影和状态不回到旧基础包。"""
    legacy_path = PROJECT_ROOT / LEGACY_CORE / "preference.py"
    assert not legacy_path.exists(), "legacy preference source still exists"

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
                if module == f"{LEGACY_CORE}.preference":
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy preference imports remain:\n" + "\n".join(violations)


def test_config_store_has_no_legacy_source_or_imports() -> None:
    """确保 TOML 存储只由配置基础设施持有。"""
    legacy_path = PROJECT_ROOT / LEGACY_CORE / "config_store.py"
    assert not legacy_path.exists(), "legacy config store source still exists"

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
                if module == f"{LEGACY_CORE}.config_store":
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy config store imports remain:\n" + "\n".join(violations)


def test_configuration_layers_have_no_legacy_sources_or_imports() -> None:
    """确保配置 schema、分层和会话只由基础设施配置包持有。"""
    legacy_paths = (
        PROJECT_ROOT / LEGACY_CORE / "config.py",
        PROJECT_ROOT / LEGACY_CORE / "config_layers.py",
        PROJECT_ROOT / LEGACY_CORE / "config_session.py",
    )
    assert not any(path.exists() for path in legacy_paths), (
        "legacy configuration sources still exist: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_paths
            if path.exists()
        )
    )

    legacy_modules = {
        f"{LEGACY_CORE}.config",
        f"{LEGACY_CORE}.config_layers",
        f"{LEGACY_CORE}.config_session",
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
        "legacy configuration imports remain:\n" + "\n".join(violations)
    )


def test_runtime_paths_have_no_legacy_application_module() -> None:
    """确保用户数据目录和运行时数据库路径由配置基础设施持有。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "paths.py"
    assert not legacy_path.is_file(), "legacy application paths module still exists"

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
                if module == f"{LEGACY_APP}.paths" or module.startswith(f"{LEGACY_APP}.paths."):
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy application path imports remain:\n" + "\n".join(violations)


def test_runtime_asset_and_attachment_boundaries_have_no_legacy_sources() -> None:
    """确保升级资产和附件输入状态不再挂在应用根目录。"""
    legacy_paths = (
        PROJECT_ROOT / LEGACY_APP / "assets.py",
        PROJECT_ROOT / LEGACY_APP / "attach.py",
    )
    assert not any(path.is_file() for path in legacy_paths), (
        "legacy asset/attachment sources still exist: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_paths
            if path.is_file()
        )
    )

    legacy_modules = {
        f"{LEGACY_APP}.assets",
        f"{LEGACY_APP}.attach",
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
                if module in legacy_modules or any(
                    module.startswith(f"{legacy}.") for legacy in legacy_modules
                ):
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, (
        "legacy asset/attachment imports remain:\n" + "\n".join(violations)
    )


def test_mcp_runtime_has_no_legacy_root_package_or_imports() -> None:
    """确保 MCP 配置、连接、会话和结果工具统一归入 runtime/mcp。"""
    legacy_root = PROJECT_ROOT / LEGACY_APP / "mcp"
    legacy_sources = tuple(legacy_root.rglob("*.py"))
    assert not legacy_sources, (
        "legacy MCP sources still exist: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_sources
        )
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
                if module == f"{LEGACY_APP}.mcp" or module.startswith(f"{LEGACY_APP}.mcp."):
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, "legacy MCP imports remain:\n" + "\n".join(violations)


def test_mcp_stdio_adapter_is_owned_by_frontends() -> None:
    """确保 stdio MCP 入站适配器已迁入前端边界。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "server.py"
    target_path = PROJECT_ROOT / "frontends" / "mcp" / "server.py"
    assert not legacy_path.is_file(), "legacy MCP stdio adapter still exists"
    assert target_path.is_file(), "frontend MCP stdio adapter is missing"

    tree = ast.parse(
        target_path.read_text(encoding="utf-8-sig"),
        filename=str(target_path),
    )
    definitions = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {
        "McpServerRuntime",
        "create_mcp_server",
        "run_mcp_server",
    } <= definitions

    target_modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            target_modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            target_modules.append(node.module or "")
    assert f"{LEGACY_APP}.runtime.turns.root" not in target_modules
    assert f"{LEGACY_APP}.interaction.environment" not in target_modules

    violations: list[str] = []
    legacy_module = f"{LEGACY_APP}.runtime.mcp.server"
    for path in _all_python_sources():
        source_tree = _parsed_source(path)
        for node in ast.walk(source_tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            if legacy_module in modules:
                violations.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}")
    assert not violations, "legacy MCP stdio imports remain:\n" + "\n".join(violations)


def test_mcp_lifecycle_owner_is_harness_owned() -> None:
    """确保 MCP 生命周期所有者只依赖 Harness 端口和注入工厂。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "lifecycle.py"
    owner_path = PROJECT_ROOT / "agent" / "harness" / "mcp" / "owner.py"

    assert not legacy_path.is_file(), "legacy MCP lifecycle owner still exists"
    assert owner_path.is_file(), "Harness MCP lifecycle owner is missing"

    tree = ast.parse(owner_path.read_text(encoding="utf-8-sig"), filename=str(owner_path))
    classes = {
        node.name
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }
    assert "McpRuntimeOwner" in classes
    assert "McpRuntime" not in classes

    violations: list[str] = []
    legacy_module = f"{LEGACY_APP}.runtime.mcp." + "lifecycle"
    for path in _all_python_sources():
        source_tree = _parsed_source(path)
        for node in ast.walk(source_tree):
            imported_module = ""
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                imported_module = node.module or ""
            elif isinstance(node, ast.Import):
                imported_module = next(
                    (
                        alias.name
                        for alias in node.names
                        if alias.name == legacy_module
                    ),
                    "",
                )
            if imported_module == legacy_module:
                violations.append(
                    f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}"
                )
    assert not violations, "legacy MCP lifecycle imports remain:\n" + "\n".join(
        violations
    )

    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            alias.name.startswith(LEGACY_APP) for alias in node.names
        ):
            violations.append(f"{owner_path.relative_to(PROJECT_ROOT)}:{node.lineno}")
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            module = node.module or ""
            if module.startswith(LEGACY_APP):
                violations.append(f"{owner_path.relative_to(PROJECT_ROOT)}:{node.lineno}")
    assert not violations, "Harness MCP owner crosses legacy boundary:\n" + "\n".join(
        violations
    )

    port_source = (
        PROJECT_ROOT / "agent" / "ports" / "mcp_runtime.py"
    ).read_text(encoding="utf-8-sig")
    assert "class McpRuntimeContext" not in port_source
    assert "def selections(" in port_source and "def observe(" in port_source
    assert "use_tools" not in port_source and "call_hook_tool" not in port_source
    adapter = (PROJECT_ROOT / "agent/adapters/protocol/native_extensions.py").read_text(encoding="utf-8")
    assert "mcpServerStatus/list" in adapter and "mcp_servers" in adapter


def test_tool_service_lifecycle_adapter_is_owned_by_infrastructure() -> None:
    """确保服务生命周期和具体工具服务能力均由 infrastructure 持有。"""
    adapter_path = PROJECT_ROOT / "infrastructure" / "services" / "tool_service_capability.py"
    owner_path = PROJECT_ROOT / "infrastructure" / "services" / "runtime_owner.py"
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "service_lifecycle.py"

    assert adapter_path.is_file(), "Tool service lifecycle adapter is missing"
    assert owner_path.is_file(), "service runtime owner is missing"
    assert not legacy_path.is_file(), "legacy service runtime owner still exists"
    owner_source = owner_path.read_text(encoding="utf-8-sig")
    assert "class ServiceRuntimeOwner" in owner_source
    assert LEGACY_APP not in owner_source

    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0:
                module = node.module or ""
                if module == f"{LEGACY_APP}.runtime.mcp.service_lifecycle":
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}"
                    )

    assert not violations, "legacy tool service adapter imports remain:\n" + "\n".join(
        violations
    )


def test_service_runtime_setup_is_infrastructure_owned() -> None:
    """确保服务 setup 归基础设施、前台启动编排归可替换前端。"""
    setup_path = PROJECT_ROOT / "infrastructure" / "services" / "runtime_setup.py"
    environment_path = (
        PROJECT_ROOT
        / "infrastructure"
        / "services"
        / "tool_service_environment.py"
    )
    runtime_path = PROJECT_ROOT / "frontends" / "tool_service" / "runtime.py"
    legacy_paths = (
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "service_runtime.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "service_exec_env.py",
    )
    assert setup_path.is_file(), "service runtime setup module is missing"
    assert environment_path.is_file(), "Tool service environment adapter is missing"
    assert runtime_path.is_file(), "frontend tool service orchestration is missing"
    assert not any(path.is_file() for path in legacy_paths)

    setup_source = setup_path.read_text(encoding="utf-8-sig")
    environment_source = environment_path.read_text(encoding="utf-8-sig")
    runtime_source = runtime_path.read_text(encoding="utf-8-sig")
    assert LEGACY_APP not in setup_source
    assert LEGACY_APP not in environment_source
    assert LEGACY_APP not in runtime_source
    assert "prepend_runtime_paths" not in setup_source
    assert "prepend_runtime_paths" not in runtime_source

    moved_names = {
        "runtime_status",
        "resolve_service_runtime",
        "verify_runtime_paths",
        "authorize_runtime_files",
        "service_runtime_asset_missing",
        "ensure_runtime_started",
    }
    runtime_tree = ast.parse(
        runtime_path.read_text(encoding="utf-8-sig"),
        filename=str(runtime_path),
    )
    definitions = {
        node.name
        for node in runtime_tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert not definitions.intersection(moved_names)

    violations: list[str] = []
    for path in _all_python_sources():
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level != 0:
                continue
            if node.module not in {
                f"{LEGACY_APP}.runtime.mcp.service_runtime",
                f"{LEGACY_APP}.runtime.mcp.service_exec_env",
            }:
                continue
            violations.append(
                f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> "
                f"{node.module}"
            )
    assert not violations, "legacy tool service imports remain:\n" + "\n".join(violations)


def test_external_mcp_infrastructure_has_responsibility_modules() -> None:
    """MCP 基础设施只持有服务注册配置及错误展示适配。"""
    target_root = PROJECT_ROOT / "infrastructure" / "mcp"
    assert {
        path.name
        for path in target_root.glob("*.py")
    } == {
        "__init__.py",
        "errors.py",
        "registry.py",
        "settings.py",
    }

    legacy_paths = (
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "config.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "errors.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "external.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "group.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "local.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "registry.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "session_adapter.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "status.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "tool_progress.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "tool_result.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "tool_runtime.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "tool_store.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "mcp" / "tools.py",
    )
    assert not any(path.is_file() for path in legacy_paths)

    violations = _forbidden_imports(
        "infrastructure/mcp",
        {"backend", "engine", "frontends", LEGACY_APP, LEGACY_CORE, "server"},
    )
    assert not violations, "MCP infrastructure crosses its boundary:\n" + (
        "\n".join(violations)
    )

    legacy_imports = _forbidden_module_imports(
        ".",
        {
            f"{LEGACY_APP}.runtime.mcp.config",
            f"{LEGACY_APP}.runtime.mcp.errors",
            f"{LEGACY_APP}.runtime.mcp.external",
            f"{LEGACY_APP}.runtime.mcp.group",
            f"{LEGACY_APP}.runtime.mcp.local",
            f"{LEGACY_APP}.runtime.mcp.registry",
            f"{LEGACY_APP}.runtime.mcp.session_adapter",
            f"{LEGACY_APP}.runtime.mcp.status",
            f"{LEGACY_APP}.runtime.mcp.tool_progress",
            f"{LEGACY_APP}.runtime.mcp.tool_result",
            f"{LEGACY_APP}.runtime.mcp.tool_runtime",
            f"{LEGACY_APP}.runtime.mcp.tool_store",
            f"{LEGACY_APP}.runtime.mcp.tools",
        },
    )
    assert not legacy_imports, "legacy MCP infrastructure imports remain:\n" + (
        "\n".join(legacy_imports)
    )


def test_mcp_oauth_contracts_do_not_depend_on_storage_or_sdk() -> None:
    """凭据值和端口保持纯契约，系统后端不能反向取得 MCP 生命周期。"""
    boundaries = {
        "agent/domain/mcp_oauth.py": {"infrastructure", "frontends", "keyring", "mcp", "pydantic"},
        "agent/domain/mcp_authorization.py": {"infrastructure", "frontends", "keyring", "mcp", "pydantic"},
        "agent/ports/mcp_oauth.py": {"infrastructure", "frontends", "keyring", "mcp", "prompt_toolkit"},
    }
    violations: list[str] = []
    for filename, forbidden in boundaries.items():
        tree = _parsed_source(PROJECT_ROOT / filename)
        for node in ast.walk(tree):
            modules: tuple[str, ...] = ()
            if isinstance(node, ast.Import):
                modules = tuple(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = (node.module or "",)
            for module in modules:
                if any(module == name or module.startswith(f"{name}.") for name in forbidden):
                    violations.append(f"{filename}:{node.lineno} -> {module}")
    assert not violations, "MCP OAuth ownership violations:\n" + "\n".join(violations)


def test_local_tool_contracts_have_single_ownership_boundary() -> None:
    """确保本地工具契约与 MCP 注册表不在旧能力包中重复实现。"""
    legacy_paths = (
        PROJECT_ROOT / LEGACY_APP / "builtin_tools" / "registry.py",
        PROJECT_ROOT / LEGACY_APP / "builtin_tools" / "permissions.py",
        PROJECT_ROOT / LEGACY_APP / "builtin_tools" / "types.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "registry.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "result.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "planning.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "subagents.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "types.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "update_plan.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "view_image.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "coding" / "schemas.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "coding" / "native.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "coding" / "__init__.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "factory.py",
        PROJECT_ROOT / LEGACY_APP / "client_tools" / "__init__.py",
        PROJECT_ROOT / LEGACY_APP / "native_coding" / "execution_authorization.py",
    )
    assert not any(path.is_file() for path in legacy_paths)
    assert not any(
        (PROJECT_ROOT / LEGACY_APP / "builtin_tools").glob("*.py")
    )

    legacy_modules = {
        f"{LEGACY_APP}.builtin_tools.registry",
        f"{LEGACY_APP}.builtin_tools.permissions",
        f"{LEGACY_APP}.builtin_tools.types",
        f"{LEGACY_APP}.client_tools.registry",
        f"{LEGACY_APP}.client_tools.result",
        f"{LEGACY_APP}.client_tools.planning",
        f"{LEGACY_APP}.client_tools.subagents",
        f"{LEGACY_APP}.client_tools.types",
        f"{LEGACY_APP}.client_tools.update_plan",
        f"{LEGACY_APP}.client_tools.view_image",
        f"{LEGACY_APP}.client_tools.coding.schemas",
        f"{LEGACY_APP}.client_tools.coding.native",
        f"{LEGACY_APP}.client_tools.factory",
        f"{LEGACY_APP}.native_coding.execution_authorization",
    }
    violations = _forbidden_module_imports(".", legacy_modules)
    assert not violations, "legacy local tool imports remain:\n" + "\n".join(
        violations
    )

    for package in ("agent/application/tools", "agent/harness/tools"):
        assert not any((PROJECT_ROOT / package).rglob("*.py")), package

    assert not any(
        (PROJECT_ROOT / LEGACY_APP / "client_tools").glob("**/*.py")
    )

    for name in ("local_tool_registry", "local_tool_factory", "nested_tool_results"):
        assert not (PROJECT_ROOT / "infrastructure" / "mcp" / f"{name}.py").exists()


def test_extensions_are_configured_at_process_root_and_invoked_by_kernel() -> None:
    """确保组合根只装配扩展配置，由内核完成工具发现和调用。"""
    reverse_imports = _forbidden_module_imports(
        LEGACY_APP,
        {"infrastructure.mcp.tool_runtime"},
    )
    assert not reverse_imports, "legacy application constructs tool runtime:\n" + (
        "\n".join(reverse_imports)
    )

    composition = (PROJECT_ROOT / "main.py").read_text(encoding="utf-8-sig")
    host = (PROJECT_ROOT / "composition.py").read_text(encoding="utf-8-sig")
    resources = (
        PROJECT_ROOT / "agent" / "harness" / "execution" / "resources.py"
    ).read_text(encoding="utf-8-sig")
    adapter = PROJECT_ROOT / "agent" / "adapters" / "protocol"
    extensions = (adapter / "native_extensions.py").read_text(encoding="utf-8")
    capabilities = (adapter / "native_config.py").read_text(encoding="utf-8")
    assert "issue_token=issue_tool_token" in host
    assert "service_token=self._local_service_token" in host
    assert "await manager.verified_instance()" in host
    assert "return self.execution.service_token()" in host
    assert "bearer_token_env_var" in extensions
    assert "mcpServerStatus/list" in extensions
    assert '"dynamicTools": False' in capabilities
    assert "create_tool_runtime" not in composition
    assert "create_client_tool_registry" not in composition
    assert "client_registry" not in resources
    assert "sky_server=" in host
    assert "create_builtin_tool_registry" not in composition
    assert "ToolRuntimeSources(" not in resources
    assert "ToolRuntimeSources(" not in host
    assert "CompositeToolRuntime" not in host
    assert "build_client_tool_registry" not in host
    assert "build_builtin_tool_registry" not in host
    assert "def with_mcp_session(" not in host
    assert "def link_service_mcp(" not in host
    assert "def unlink_service_mcp(" not in host
    assert "def is_service_mcp_linked(" not in host
    assert "self.external_mcp" not in host
    assert "self.client_tools" not in host
    assert "self.builtin_tools" not in host
    assert "self.event_reporting" not in host
    for provider in ("ClientToolProvider", "BuiltinToolProvider", "ExternalMcpProvider", "ServiceMcpProvider"):
        assert provider not in resources + composition + host + extensions


def test_frontend_output_sanitizer_has_no_legacy_source() -> None:
    """确保前端输出脱敏不再由旧应用平铺模块持有。"""
    target_path = PROJECT_ROOT / "frontends" / "output" / "sanitize.py"
    legacy_path = PROJECT_ROOT / LEGACY_APP / "stream_sanitize.py"
    assert target_path.is_file()
    assert not legacy_path.is_file()

    legacy_imports = _forbidden_module_imports(
        ".",
        {f"{LEGACY_APP}.stream_sanitize"},
    )
    assert not legacy_imports, "legacy sanitizer imports remain:\n" + (
        "\n".join(legacy_imports)
    )


def test_process_encoding_has_one_platform_owner() -> None:
    """确保进程输出解码只由平台基础设施实现。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "native_coding" / "encoding.py"
    assert not legacy_path.is_file(), "legacy native coding encoding still exists"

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
                if module == f"{LEGACY_APP}.native_coding.encoding":
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, (
        "legacy native coding encoding imports remain:\n" + "\n".join(violations)
    )


def test_workspace_process_boundaries_have_no_legacy_sources() -> None:
    """确保进程树、工作区命令和 Git 差异由内核持有。"""
    legacy_paths = (
        PROJECT_ROOT / LEGACY_APP / "runtime" / "processes.py",
        PROJECT_ROOT / LEGACY_APP / "native_coding" / "workspace_command.py",
        PROJECT_ROOT / LEGACY_APP / "native_coding" / "git_diff.py",
    )
    assert not any(path.is_file() for path in legacy_paths), (
        "legacy workspace/process sources still exist: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_paths
            if path.is_file()
        )
    )

    legacy_modules = {
        f"{LEGACY_APP}.runtime.processes",
        f"{LEGACY_APP}.native_coding.workspace_command",
        f"{LEGACY_APP}.native_coding.git_diff",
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
        "legacy workspace/process imports remain:\n" + "\n".join(violations)
    )


def test_workspace_infrastructure_does_not_own_coding_tools() -> None:
    """宿主保留工作区选择、搜索与展示，工具执行由内核负责。"""
    legacy_root = PROJECT_ROOT / LEGACY_APP / "native_coding"
    assert not any(legacy_root.rglob("*.py"))

    legacy_imports = _forbidden_module_imports(
        ".",
        {f"{LEGACY_APP}.native_coding"},
    )
    assert not legacy_imports, "legacy workspace imports remain:\n" + (
        "\n".join(legacy_imports)
    )

    for package in ("agent/domain/patches", "infrastructure/workspace/patches"):
        assert not any((PROJECT_ROOT / package).rglob("*.py"))

    infrastructure_violations = _forbidden_imports(
        "infrastructure/workspace",
        {"backend", "engine", "frontends", LEGACY_APP, LEGACY_CORE, "server"},
    )
    assert not infrastructure_violations, (
        "workspace infrastructure crosses boundaries:\n"
        + "\n".join(infrastructure_violations)
    )

    assert not (PROJECT_ROOT / "infrastructure/workspace/runtime.py").exists()
    ports = _parsed_source(PROJECT_ROOT / "agent/ports/workspace.py")
    classes = {node.name for node in ports.body if isinstance(node, ast.ClassDef)}
    assert {"FileSearchPort", "WorkspaceChangePort"} <= classes
    assert not classes.intersection({"WorkspaceCoding", "NativeCoding"})

    composition = (PROJECT_ROOT / "main.py").read_text(encoding="utf-8-sig")
    assert "WorkspaceCoding" not in composition
    assert f"from {LEGACY_APP}.native_coding" not in composition


def test_command_safety_has_platform_ownership() -> None:
    """确保跨平台危险命令识别不再由 native coding 包持有。"""
    legacy_root = PROJECT_ROOT / LEGACY_APP / "native_coding" / "exec" / "command_safety"
    legacy_sources = tuple(legacy_root.rglob("*.py"))
    assert not legacy_sources, (
        "legacy command safety sources still exist: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_sources
        )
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
                if (
                    module == f"{LEGACY_APP}.native_coding.exec.command_safety"
                    or module.startswith(f"{LEGACY_APP}.native_coding.exec.command_safety.")
                ):
                    violations.append(
                        f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}"
                    )

    assert not violations, (
        "legacy command safety imports remain:\n" + "\n".join(violations)
    )


def test_kernel_owns_interactive_process_sessions_and_sandbox() -> None:
    """用户命令、后台终端和沙箱通过内核操作，宿主保留平台辅助能力。"""
    platform = PROJECT_ROOT / "infrastructure" / "platform"
    for name in (
        "pty", "network", "process_sessions", "output_decoder", "sandbox", "sandbox_denials", "shell_runtime",
    ):
        assert not (platform / f"{name}.py").exists(), name
        assert not any((platform / name).rglob("*.py")), name
    assert (platform / "process_capture.py").is_file()
    assert (platform / "shell_tools.py").is_file()
    assert not (PROJECT_ROOT / "agent/ports/interactive_process.py").exists()
    ports = _parsed_source(PROJECT_ROOT / "agent/ports/process_tools.py")
    assert {node.name for node in ports.body if isinstance(node, ast.ClassDef)} == {
        "KernelTerminal", "KernelTerminalPort",
    }

    legacy_paths = (
        PROJECT_ROOT / LEGACY_APP / "native_coding" / "exec" / "process_capture.py",
        PROJECT_ROOT / LEGACY_APP / "native_coding" / "exec" / "process_session.py",
        PROJECT_ROOT / LEGACY_APP / "native_coding" / "exec" / "output_decoder.py",
        PROJECT_ROOT / LEGACY_APP / "native_coding" / "exec" / "sandbox_client.py",
        PROJECT_ROOT / LEGACY_APP / "native_coding" / "exec" / "shell_runtime.py",
    )
    assert not any(path.is_file() for path in legacy_paths), (
        "legacy process execution sources still exist: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_paths
            if path.is_file()
        )
    )

    legacy_prefix = f"{LEGACY_APP}.native_coding.exec."
    legacy_modules = {
        f"{legacy_prefix}process_capture",
        f"{legacy_prefix}process_session",
        f"{legacy_prefix}output_decoder",
        f"{legacy_prefix}sandbox_client",
        f"{legacy_prefix}shell_runtime",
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
        "legacy process execution imports remain:\n" + "\n".join(violations)
    )

    for name in ("main.py", "composition.py"):
        source = (PROJECT_ROOT / name).read_text(encoding="utf-8-sig")
        assert "infrastructure.platform.sandbox" not in source
        assert "SandboxClient(" not in source
        assert "ProcessSessionManager(" not in source

    adapter = PROJECT_ROOT / "agent" / "adapters" / "protocol"
    tasks = (adapter / "native_tasks.py").read_text(encoding="utf-8")
    terminals = (adapter / "native_terminals.py").read_text(encoding="utf-8")
    assert "thread/shellCommand" in tasks
    assert "thread/backgroundTerminals/list" in terminals
    assert "thread/backgroundTerminals/terminate" in terminals


def test_hook_output_spill_is_not_host_owned() -> None:
    """确保 Hook 大输出的临时文件生命周期由平台基础设施持有。"""
    legacy_path = PROJECT_ROOT / LEGACY_APP / "runtime" / "hooks" / "output_spill.py"
    assert not legacy_path.is_file(), "legacy Hook output spill source still exists"

    legacy_modules = {f"{LEGACY_APP}.runtime.hooks.output_spill"}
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
        "legacy Hook output spill imports remain:\n" + "\n".join(violations)
    )

    assert not (PROJECT_ROOT / "infrastructure/platform/hook_output_spill.py").exists()


def test_sky_mcp_has_no_python_execution_bridge() -> None:
    sidecars = PROJECT_ROOT / "infrastructure" / "sidecars"
    assert not list((sidecars / "javascript").glob("*.py"))
    assert {p.name for p in (sidecars / "desktop").glob("*.py")} == {"__init__.py", "install.py"}
    sky = (sidecars / "sky.py").read_text(encoding="utf-8")
    assert '"--stdio"' in sky and "subprocess" not in sky and "call_tool" not in sky
    assert not (PROJECT_ROOT / "agent" / "harness" / "sessions" / "desktop.py").exists()


def test_runtime_environment_helpers_have_platform_ownership() -> None:
    """确保 shell 工具路由和工作区探测不再由 runtime 持有。"""
    legacy_paths = (
        PROJECT_ROOT / LEGACY_APP / "runtime" / "environment" / "shell_tools.py",
        PROJECT_ROOT / LEGACY_APP / "runtime" / "environment" / "workspace.py",
    )
    assert not any(path.is_file() for path in legacy_paths), (
        "legacy runtime environment sources still exist: "
        + ", ".join(
            str(path.relative_to(PROJECT_ROOT))
            for path in legacy_paths
            if path.is_file()
        )
    )

    legacy_modules = {
        f"{LEGACY_APP}.runtime.environment.shell_tools",
        f"{LEGACY_APP}.runtime.environment.workspace",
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
        "legacy runtime environment imports remain:\n" + "\n".join(violations)
    )


def test_workspace_change_resets_service_state_without_creating_a_runtime() -> None:
    """工作区变更不再创建宿主执行环境，仍需重置服务状态。"""
    harness = PROJECT_ROOT / "agent" / "harness"
    assert not (harness / "workspace_runtime.py").exists()
    change = (harness / "sessions/workspace_change.py").read_text(encoding="utf-8")
    assert "def commit(" in change and "self._external_mcp.reset()" in change
    legacy_path = (
        PROJECT_ROOT
        / LEGACY_APP
        / "runtime"
        / "environment"
        / "coding_lifecycle.py"
    )
    assert not legacy_path.is_file(), "legacy workspace runtime owner still exists"

    legacy_modules = {
        f"{LEGACY_APP}.runtime.environment.coding_lifecycle",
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
        "legacy workspace runtime imports remain:\n" + "\n".join(violations)
    )


def test_environment_snapshot_capture_has_application_ownership() -> None:
    """确保环境快照采集核心脱离 runtime 目录和 Controller 实现。"""
    legacy_path = (
        PROJECT_ROOT
        / LEGACY_APP
        / "runtime"
        / "environment"
        / "snapshot.py"
    )
    assert not legacy_path.is_file(), "legacy environment snapshot source still exists"

    legacy_modules = {
        f"{LEGACY_APP}.runtime.environment.snapshot",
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
        "legacy environment snapshot imports remain:\n" + "\n".join(violations)
    )

    application_path = PROJECT_ROOT / "agent" / "application" / "turns" / "environment.py"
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
        "environment application core crosses its boundary:\n"
        + "\n".join(application_violations)
    )
