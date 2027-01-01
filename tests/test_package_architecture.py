# -*- coding: utf-8 -*-

"""审计全仓源码清单、模块格式、基础依赖方向和测试树入口。"""


import ast
import re

from metadata import const
from tests.architecture.source_inventory import (
    LEGACY_APP,
    LEGACY_CORE,
    LEGACY_NOVA,
    NON_REPOSITORY_DIRECTORY_NAMES,
    PROJECT_ROOT,
    TESTS_ROOT,
    all_python_sources as _all_python_sources,
    forbidden_imports as _forbidden_imports,
    forbidden_module_imports as _forbidden_module_imports,
    is_import_block_node as _is_import_block_node,
    is_main_guard as _is_main_guard,
    parsed_source as _parsed_source,
    production_python_sources as _production_python_sources,
)


def test_client_does_not_interpolate_caught_exceptions_into_messages() -> None:
    """阻止在异常处理分支中将捕获对象直接拼回另一条消息。"""
    violations: list[str] = []
    for path in _production_python_sources():
        relative = path.relative_to(PROJECT_ROOT)
        if relative.parts[0] not in {"agent", "frontends", "infrastructure", "protocol", "main.py", "composition.py"}:
            continue
        for handler in ast.walk(_parsed_source(path)):
            if not isinstance(handler, ast.ExceptHandler) or not handler.name:
                continue
            for node in ast.walk(handler):
                if not isinstance(node, ast.FormattedValue):
                    continue
                value = node.value
                if isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
                    if value.func.id in {"str", "repr"} and value.args:
                        value = value.args[0]
                if isinstance(value, ast.Name) and value.id == handler.name:
                    violations.append(f"{relative}:{node.lineno}")
    assert not violations, "raw exception interpolation:\n" + "\n".join(violations)


def test_python_source_inventory_excludes_non_repository_directories() -> None:
    """确保架构审计不会读取虚拟环境、缓存或生成目录。"""
    violations: list[str] = []
    for path in _all_python_sources():
        relative = path.relative_to(PROJECT_ROOT)
        if NON_REPOSITORY_DIRECTORY_NAMES.intersection(relative.parts) or any(
            part.endswith(".egg-info")
            for part in relative.parts
        ):
            violations.append(str(relative))

    assert not violations, (
        "architecture inventory includes non-repository sources:\n"
        + "\n".join(violations)
    )


def test_tests_root_contains_only_stable_entrypoints() -> None:
    """确保业务测试不会重新回到 tests 根目录平铺。"""
    allowed_files = {
        "README.md",
        "conftest.py",
        "test_package_architecture.py",
    }
    unexpected = sorted(
        path.name
        for path in TESTS_ROOT.iterdir()
        if path.is_file() and path.name not in allowed_files
    )

    assert unexpected == []


def test_tests_do_not_create_generic_utility_packages() -> None:
    """确保共享测试代码按真实能力命名而不是进入通用收纳包。"""
    forbidden_packages = {
        "common",
        "support",
        "utils",
    }
    present = sorted(
        path.name
        for path in TESTS_ROOT.iterdir()
        if path.is_dir() and path.name in forbidden_packages
    )

    assert present == []


def test_tool_service_is_independent_of_client_packages() -> None:
    """客户端及其测试不得直接导入子进程实现，工具服务也不能反向导入客户端。"""
    client = {"agent", "frontends", "protocol", "infrastructure", "metadata", "observability"}
    violations = _forbidden_imports("sidecars/helix", client | {"main", "composition", "tools"})
    for package in client | {"tests"}:
        violations.extend(_forbidden_imports(package, {"backend", "sidecars"}))
    assert violations == []


def test_client_does_not_implement_a_tool_dispatcher_or_mcp_client() -> None:
    """允许对外 MCP 服务端和启动探测，外接工具的注册与调用必须由内核负责。"""
    violations: list[str] = []
    retired_methods = {"call_tool", "list_tools", "with_mcp_session", "register_tool"}
    retired_requests = {"tools/list", "tools/call", "thread/tools/replace", "item/tool/call"}
    for path in _production_python_sources():
        for node in ast.walk(_parsed_source(path)):
            if isinstance(node, ast.ImportFrom):
                modules = {node.module or ""}
                if node.module == "mcp":
                    modules.update(f"mcp.{alias.name}" for alias in node.names)
            elif isinstance(node, ast.Import):
                modules = {alias.name for alias in node.names}
            elif isinstance(node, ast.Constant) and node.value in retired_requests:
                violations.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {node.value}")
                continue
            elif isinstance(node, ast.Call) and isinstance(node.func, (ast.Name, ast.Attribute)):
                method = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
                if method in retired_methods:
                    violations.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {method}")
                continue
            else:
                continue
            for module in modules:
                if module.startswith("mcp.client.") or module in {
                    "mcp.client", "mcp.ClientSession", "mcp.StdioServerParameters",
                }:
                    violations.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno} -> {module}")
    assert not violations, "client owns tool dispatch:\n" + "\n".join(violations)


def test_historical_tool_results_are_only_referenced_by_session_deletion() -> None:
    """旧工具流水只允许删除历史记录，现行轮次使用内核协议回执。"""
    assert not any((PROJECT_ROOT / "agent/stores/effects").rglob("*.py"))
    deletion = PROJECT_ROOT / "agent/stores/sessions/deletion.py"
    tables = ("local_effects", "local_tool_results")
    for path in _production_python_sources():
        source = path.read_text(encoding="utf-8").lower()
        if not any(table in source for table in tables):
            continue
        assert path == deletion, path
        for node in ast.walk(_parsed_source(path)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                sql = " ".join(node.value.lower().split())
                if any(table in sql for table in tables):
                    assert not sql.startswith(("create ", "insert ", "update ", "replace ")), sql
    cleanup = deletion.read_text(encoding="utf-8")
    assert "self._delete_historical_results(" in cleanup
    assert "?mode=rw" in cleanup
    for table in tables:
        assert f"DELETE FROM {table} WHERE cid = ? AND sid = ?" in cleanup
    turn_setup = (PROJECT_ROOT / "agent/adapters/protocol/turn_setup.py").read_text(encoding="utf-8")
    assert "client.submit_once(" in turn_setup
    receipts = (PROJECT_ROOT / "protocol/eidos/receipts.py").read_text(encoding="utf-8")
    assert "class ReceiptStore:" in receipts


def test_movable_tests_do_not_derive_root_from_file_depth() -> None:
    """确保可迁移测试从 pytest fixture 接收仓库根。"""
    violations: list[str] = []
    stable_entrypoint = TESTS_ROOT / "test_package_architecture.py"
    for path in TESTS_ROOT.rglob("*.py"):
        if path == stable_entrypoint:
            continue
        tree = _parsed_source(path)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Subscript):
                continue
            parents = node.value
            if (
                isinstance(parents, ast.Attribute)
                and parents.attr == "parents"
                and any(
                    isinstance(child, ast.Name) and child.id == "__file__"
                    for child in ast.walk(parents.value)
                )
            ):
                relative = path.relative_to(PROJECT_ROOT)
                violations.append(f"{relative}:{node.lineno}")

    assert violations == []


def test_python_sources_start_with_canonical_header() -> None:
    """宿主与协议 SDK 均使用中性文件头，协议源码不含宿主品牌。"""
    violations: list[str] = []

    for path in _production_python_sources():
        relative = path.relative_to(PROJECT_ROOT)
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        header_index = int(bool(lines) and lines[0].startswith("#!"))
        sdk = relative.parts[0] == "protocol"
        canonical_header = (
            "# -*- coding: utf-8 -*-",
            "# Notes: ==== Runtime ====",
        )
        if tuple(lines[header_index:header_index + 2]) != canonical_header:
            violations.append(str(relative))
            continue
        if sdk and any(const.APP_NAME in line.casefold() for line in lines):
            violations.append(f"{relative} contains a host brand in the protocol SDK")

    assert not violations, "production modules lack the canonical header:\n" + "\n".join(
        violations
    )


def test_source_names_and_docstrings_are_brand_neutral() -> None:
    """检查源码、资源文件名和代码定义及其文档，不为入口文件保留例外。"""
    brands = (const.APP_NAME, "helix", const.APP_CN, "双螺旋")
    violations: list[str] = []
    for path in _all_python_sources():
        relative = path.relative_to(PROJECT_ROOT)
        if any(brand in path.stem.casefold() for brand in brands):
            violations.append(str(relative))
        for node in ast.walk(_parsed_source(path)):
            if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            name = "" if isinstance(node, ast.Module) else node.name
            doc = ast.get_docstring(node, clean=False) or ""
            if any(brand in name.casefold() or brand in doc.casefold() for brand in brands):
                violations.append(f"{relative} {name}")
    for path in (PROJECT_ROOT / "schematic" / "resources").rglob("*"):
        if path.is_file() and any(brand in path.stem.casefold() for brand in brands):
            violations.append(str(path.relative_to(PROJECT_ROOT)))
    assert not violations, violations


def test_client_display_text_excludes_legacy_brand_literals() -> None:
    """拦截旧品牌字面量。新显示名可与领域术语重名，改名效果由隔离构建测试验证。"""
    names = {const.APP_DESC, const.APP_CN, "Helix", "双螺旋"}
    violations: list[str] = []
    for path in _production_python_sources():
        relative = path.relative_to(PROJECT_ROOT)
        if relative.parts[0] not in {"agent", "frontends", "infrastructure", "observability"}:
            continue
        source = path.read_text(encoding="utf-8")
        if any(word in source for word in names):
            violations.append(str(relative))
    assets = PROJECT_ROOT / "infrastructure/services/configuration_host/assets"
    for path in assets.rglob("*"):
        if path.suffix not in {".html", ".js", ".css", ".webmanifest"}:
            continue
        source = path.read_text(encoding="utf-8")
        if any(word in source for word in names | {const.APP_NAME.upper()}):
            violations.append(str(path.relative_to(PROJECT_ROOT)))
    assert not violations, violations


def test_published_copy_excludes_legacy_brand_literals() -> None:
    """仓库首页标题与产品元数据保持一致，正文只保留命令、环境变量、安装路径及外部地址。"""
    site = PROJECT_ROOT / "website" / "docs"
    npm = PROJECT_ROOT / "npm"
    sources = [
        *PROJECT_ROOT.glob("ARCHITECTURE*.md"),
        PROJECT_ROOT / "README.md",
        PROJECT_ROOT / "LICENSE.md",
        PROJECT_ROOT / "build.iss",
        PROJECT_ROOT / "schematic" / "resources" / "documents" / "app_license.txt",
        *(PROJECT_ROOT / "tests" / "fixtures" / "cua_windows").glob("*.cs"),
        *(PROJECT_ROOT / "tests" / "fixtures" / "cua_encoding").glob("*.cs"),
        PROJECT_ROOT / "sidecars" / "helix" / "compile.md",
        *(PROJECT_ROOT / "sidecars" / "helix" / "web").glob("*.html"),
        PROJECT_ROOT / "sidecars" / "helix" / "web" / "static" / "site.webmanifest",
        *(PROJECT_ROOT / "docs").rglob("*.md"),
        *(PROJECT_ROOT / ".github" / "workflows").glob("*.yml"),
        *npm.glob("*.md"),
        *(npm / "packages").glob("*/README.md"),
        *(npm / "packages").glob("*/package.json"),
        *(npm / "packages").glob("*/bin/*.js"),
        *site.glob("*.md"),
        site / "package.json",
        site / "package-lock.json",
        site / "docs_manifest.json",
        *(site / "src").rglob("*.astro"),
        *(site / "src" / "content" / "docs").glob("*.md"),
    ]
    heading = f"# {const.APP_DESC} · {const.APP_CN}"
    readme = PROJECT_ROOT / "README.md"
    assert readme.read_text(encoding="utf-8").splitlines()[0] == heading
    command = re.escape(const.APP_NAME)
    identifiers = re.compile(rf"\b{re.escape(const.APP_NAME.upper())}_[A-Z_]+\b")
    internal_names = re.compile(
        rf'(?:website|site)/{command}\b|{command}-documentation|id="[^"]*(?:{command}|helix)', re.I,
    )
    violations: list[str] = []
    for path in sources:
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if path == readme and number == 1:
                continue
            text = identifiers.sub("", line)
            if any(name in text for name in (const.APP_DESC, const.APP_NAME.upper(), const.APP_CN, "Helix", "双螺旋")):
                violations.append(f"{path.relative_to(PROJECT_ROOT)}:{number}")
            if internal_names.search(text):
                violations.append(f"{path.relative_to(PROJECT_ROOT)}:{number}")
    assert not violations, violations


def test_production_exports_follow_complete_import_block() -> None:
    """确保生产模块的公开声明紧随完整顶层导入区。"""
    violations: list[str] = []

    for path in _production_python_sources():
        tree = ast.parse(
            path.read_text(encoding="utf-8-sig"),
            filename=str(path),
        )
        import_block_indexes = [
            index
            for index, node in enumerate(tree.body)
            if _is_import_block_node(node)
        ]
        export_indexes = [
            index
            for index, node in enumerate(tree.body)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "__all__"
                for target in node.targets
            )
        ]
        if not export_indexes:
            continue

        relative = path.relative_to(PROJECT_ROOT)
        if len(export_indexes) != 1:
            violations.append(f"{relative} declares __all__ more than once")
            continue
        first_statement_index = int(
            bool(tree.body) and ast.get_docstring(tree, clean=False) is not None
        )
        expected_index = (
            import_block_indexes[-1] + 1
            if import_block_indexes
            else first_statement_index
        )
        if export_indexes[0] != expected_index:
            violations.append(
                f"{relative} must declare __all__ after its complete import block"
            )

    assert not violations, "invalid production __all__ placement:\n" + "\n".join(
        violations
    )


def test_production_modules_end_with_one_main_guard() -> None:
    """确保非包生产模块以唯一的直接执行入口收尾。"""
    expected_suffix = "\n\n\nif __name__ == '__main__':\n    pass\n"
    violations: list[str] = []

    for path in _production_python_sources():
        if path.name == "__init__.py":
            continue
        source = path.read_text(encoding="utf-8-sig")
        tree = ast.parse(source, filename=str(path))
        main_guards = [node for node in tree.body if _is_main_guard(node)]
        relative = path.relative_to(PROJECT_ROOT)
        if len(main_guards) != 1 or tree.body[-1] is not main_guards[0]:
            violations.append(f"{relative} must end with exactly one main guard")
            continue
        main_guard = main_guards[0]
        if (
            len(main_guard.body) == 1
            and isinstance(main_guard.body[0], ast.Pass)
            and not source.endswith(expected_suffix)
        ):
            violations.append(f"{relative} has a non-canonical inert main guard")

    assert not violations, "production modules have invalid main guards:\n" + (
        "\n".join(violations)
    )


def test_transport_protocol_package_is_independent() -> None:
    violations = _forbidden_imports(
        "protocol",
        {"backend", "engine", LEGACY_APP, LEGACY_CORE, "server"},
    )

    assert not violations, "protocol crosses its package boundary:\n" + "\n".join(
        violations
    )


def test_protocol_layers_remain_one_directional() -> None:
    """约束 wire SDK 的 schema、transport、client 依赖方向。"""
    schema_violations = _forbidden_module_imports(
        "protocol/schema",
        {"protocol.client", "protocol.transport", "agent", LEGACY_APP, LEGACY_CORE, "engine"},
    )
    transport_violations = _forbidden_module_imports(
        "protocol/transport",
        {"protocol.client", "agent", LEGACY_APP, LEGACY_CORE, "engine"},
    )

    violations = [*schema_violations, *transport_violations]
    assert not violations, "protocol layer direction is invalid:\n" + "\n".join(
        violations
    )


def test_historical_source_packages_are_retired() -> None:
    """确保阶段 5 已退役包不能重新承载生产源码。"""
    retired_packages = (
        "backend",
        "engine",
        LEGACY_APP,
        LEGACY_CORE,
        LEGACY_NOVA,
    )
    remaining = tuple(
        path.relative_to(PROJECT_ROOT).as_posix()
        for package in retired_packages
        for path in (PROJECT_ROOT / package).rglob("*.py")
    )

    assert not remaining, "retired package sources returned:\n" + "\n".join(
        remaining
    )


def test_agent_harness_core_does_not_import_legacy_packages() -> None:
    legacy_forbidden = {
        "applications",
        "backend",
        "engine",
        "frontends",
        LEGACY_APP,
        LEGACY_CORE,
        "server",
    }
    protocol_forbidden = {*legacy_forbidden, "protocol"}
    violations = [
        *_forbidden_imports("agent/protocol", protocol_forbidden),
        *_forbidden_imports("agent/domain", legacy_forbidden),
        *_forbidden_imports("agent/ports", legacy_forbidden),
        *_forbidden_imports("agent/harness", legacy_forbidden),
        *_forbidden_imports("agent/application", legacy_forbidden),
        *_forbidden_imports(
            "agent/stores",
            {*legacy_forbidden, "infrastructure"},
        ),
    ]

    assert not violations, "agent harness imports legacy code:\n" + "\n".join(
        violations
    )
