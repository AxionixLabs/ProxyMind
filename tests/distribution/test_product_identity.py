# -*- coding: utf-8 -*-

import ast
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from metadata import const
from tests.fixtures import public_identifiers as published
from website.docs.scripts.sync_docs import render_site_metadata


@pytest.fixture
def renamed_product(repository_root: Path, tmp_path: Path) -> Path:
    """在隔离目录更改展示字面量，重新求值全部派生常量。"""
    metadata = tmp_path / "metadata"
    metadata.mkdir()
    (metadata / "__init__.py").touch()
    source = repository_root / "metadata" / "const.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    replacements = {"APP_DESC": "North & South", "APP_CN": "南北", "APP_VERSION": "9.8.7"}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            field = node.targets[0].id
            if field in replacements:
                node.value = ast.Constant(replacements.pop(field))
    assert not replacements
    (metadata / "const.py").write_text(ast.unparse(tree), encoding="utf-8")
    return tmp_path


def test_rebrand_preserves_runtime_and_wire_identities(
    renamed_product: Path, repository_root: Path,
) -> None:
    script = """
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(1, sys.argv[1])
import build
from metadata import const
from frontends.cli.arguments import create_cli_parser
from frontends.tui.prompting.commands import command_spec
from infrastructure.config import paths
from protocol.transport import auth
from tests.fixtures import public_identifiers as published

assert const.APP_DESC == "North & South"
assert const.APP_CN == "南北"
parser = create_cli_parser()
assert parser.prog == published.COMMAND
assert "North & South CLI" in parser.format_help()
assert "North & South Web" in command_spec("web").completion_meta
assert paths.CONFIG_HOME_ENV == published.CONFIG_HOME_ENV
assert paths.STATE_HOME_ENV == published.STATE_HOME_ENV
assert paths.SOURCE_ENTRY_NAME == "main.py"
assert paths.default_state_home(environment={}, user_home=Path.cwd()) == Path.cwd() / published.DEFAULT_HOME
assert const.WORKSPACE_DIRECTORY == "Workspace"
assert (const.R_COLLECTION, const.R_RECOVERY) == ("Collection", "Recovery")
assert const.MACOS_BUNDLE_ID == published.MACOS_BUNDLE_ID
with patch.object(auth.config, "service_secret", return_value="isolated-test"):
    headers = auth.build_service_headers()
assert headers["User-Agent"] == "agent-client@9.8.7"
assert headers["X-App-ID"] == "agent-client"
assert auth.build_service_query()["a"] == "agent-client"
build.write_windows_installer(Path.cwd())
for platform in ("win32", "darwin"):
    system = SimpleNamespace(platform=platform, executable=sys.executable)
    with (
        patch.object(build, "sys", system),
        patch.object(build, "prepare_kernel") as prepare_kernel,
        patch.object(build, "find_site_packages", return_value=Path.cwd()),
        patch.object(build, "check_architecture"),
        patch.object(build, "find_vcvars64", return_value="vcvars64.bat"),
        patch.object(build, "find_dumpbin", return_value="dumpbin"),
        patch.object(build.Terminal, "cmd_line", return_value=""),
    ):
        result = asyncio.run(build.packaging())
        prepare_kernel.assert_called_once_with(Path(build.__file__).resolve().parent)
    rename, flags = result[4:6]
    build.prepare_workspace(platform, rename[1])
    parent = rename[1] / "Contents" if platform == "darwin" else rename[1].parent
    structure = parent / "Structure"
    assert list(structure.iterdir()) == [structure / "Workspace"]
    assert not list((structure / "Workspace").iterdir())
    if platform == "win32":
        assert rename[1].name == "ClientRuntime"
        assert "--product-name=North & South" in flags
        assert "--product-version=9.8.7" in flags
    else:
        assert rename[1].name == "North & South.app"
        assert "--macos-app-name=North & South" in flags
        assert f"--macos-signed-app-name={published.MACOS_BUNDLE_ID}" in flags
        assert "--macos-app-version=9.8.7" in flags
    assert flags[-1] == "main.py"
    assert f"--output-folder-name={published.COMMAND}" in flags
    assert f"--output-filename={published.COMMAND}" in flags
    assert result[6][0].stem == "launch"
    assert result[6][1].stem == published.COMMAND
"""
    resources = Path("schematic/resources/documents")
    shutil.copytree(repository_root / resources, renamed_product / resources)
    subprocess.run(
        [sys.executable, "-c", script, str(repository_root)],
        cwd=renamed_product, check=True, timeout=30,
    )
    output = renamed_product / "build" / "installer"
    definitions = (output / "product.iss").read_text(encoding="utf-8-sig")
    assert '#define MyAppName "North & South"' in definitions
    assert '#define MyAppVersion "9.8.7"' in definitions
    assert '#define MyEngineName "ClientRuntime"' in definitions
    assert f'#define MyAppPublisher "{const.AUTHOR}"' in definitions
    assert f'Copyright (C) {const.APP_YEAR} {const.AUTHOR}.' in definitions
    installer = (repository_root / "build.iss").read_text(encoding="utf-8")
    assert r"DefaultDirName={autopf}\AgentClient" in installer
    assert '#define MyAppAssocKey "AgentClient.File.myp"' in installer
    launcher = repository_root / "schematic/resources/automation/launch.bat"
    assert rf"%~dp0ClientRuntime\{published.WINDOWS_EXECUTABLE}" in launcher.read_text(encoding="utf-8")
    for stage in ("before", "after"):
        text = (output / f"app_{stage}.txt").read_text(encoding="utf-8-sig")
        assert "North & South :: 南北" in text
        if stage == "after":
            assert f"`{published.COMMAND}`" in text
    render_site_metadata(renamed_product, renamed_product / "website")
    data = renamed_product / "website/src/generated/product.json"
    assert json.loads(data.read_text(encoding="utf-8")) == {
        "name": "North & South", "nameZh": "南北", "year": const.APP_YEAR, "author": const.AUTHOR,
        "origin": const.DOCS_ORIGIN, "command": published.COMMAND,
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is unavailable")
def test_renamed_platform_packages_preserve_launcher_layout(
    renamed_product: Path, repository_root: Path,
) -> None:
    npm = renamed_product / "npm"
    shutil.copytree(
        repository_root / "npm", npm,
        ignore=shutil.ignore_patterns("node_modules", "applications", "*.tgz"),
    )
    applications = renamed_product / "artifacts/client"
    windows_runtime = Path("ClientRuntime") / published.WINDOWS_EXECUTABLE
    for entry in (
        Path("North & South.app/Contents/MacOS") / published.COMMAND,
        windows_runtime,
        published.WINDOWS_LAUNCHER,
    ):
        path = applications / entry
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    for root in (applications, applications / "North & South.app/Contents"):
        (root / "Structure/Workspace").mkdir(parents=True)
        runtime = root / ("ClientRuntime" if root == applications else "MacOS")
        (runtime / ("zyra.exe" if root == applications else "zyra")).write_bytes(b"installer")
        kernel = runtime / "schematic/kernel"
        kernel.mkdir(parents=True)
        for name in ("kernel.LICENSE", "kernel.NOTICE"):
            (kernel / name).write_bytes(name.encode())
    subprocess.run(["node", "scripts/sync-applications.js"], cwd=npm, check=True, timeout=30)
    packages = npm / "packages"
    manifest = json.loads((npm / "package.json").read_text(encoding="utf-8"))
    assert set(manifest["workspaces"]) == {
        "packages/launcher", "packages/runtime-darwin", "packages/runtime-win32",
    }
    package_dir = packages / "launcher"
    launcher = json.loads((package_dir / "package.json").read_text(encoding="utf-8"))
    assert launcher["name"] == published.LAUNCHER_PACKAGE
    assert launcher["bin"] == {published.COMMAND: "bin/cli.js"}
    assert (package_dir / launcher["bin"][published.COMMAND]).is_file()
    assert "displayName" not in launcher
    assert launcher["description"] == "Command-line launcher for the desktop client."
    assert launcher["version"] == "9.8.7"
    for platform, target in (
        ("darwin", Path("Client.app/Contents/MacOS") / published.COMMAND),
        ("win32", windows_runtime),
    ):
        package = packages / f"runtime-{platform}"
        record = json.loads((package / "package.json").read_text(encoding="utf-8"))
        assert record["name"] == f"{published.LAUNCHER_PACKAGE}-{platform}"
        assert record["version"] == launcher["optionalDependencies"][record["name"]] == "9.8.7"
        system = "macOS" if platform == "darwin" else "Windows"
        assert record["description"] == f"{system} runtime for the desktop client."
        assert (package / "applications" / target).is_file()
        verify = ["node", "../../scripts/require-runtime.js", platform]
        subprocess.run(verify, cwd=package, check=True, timeout=30)
        runtime = package / "applications"
        root = runtime / "Client.app/Contents" if platform == "darwin" else runtime
        optional = (
            root / "MacOS/schematic/supports/macos" / published.MACOS_SERVICE_BUNDLE
            if platform == "darwin"
            else root / "ClientRuntime/schematic/supports/windows" / published.WINDOWS_SERVICE_DIRECTORY
        )
        optional.mkdir(parents=True)
        result = subprocess.run(verify, cwd=package, capture_output=True, text=True, timeout=30)
        assert result.returncode != 0
        assert "External tools must not be bundled" in result.stderr
        shutil.rmtree(optional.parents[1])
        binary = runtime / target.parent
        kernel = binary / "schematic/kernel"
        extra_kernel = kernel / ("windows" if platform == "win32" else "macos")
        extra_kernel.mkdir()
        result = subprocess.run(verify, cwd=package, capture_output=True, text=True, timeout=30)
        assert result.returncode != 0 and "only kernel license and notice" in result.stderr
        extra_kernel.rmdir()
        (kernel / "kernel.NOTICE").write_bytes(b"")
        result = subprocess.run(verify, cwd=package, capture_output=True, text=True, timeout=30)
        assert result.returncode != 0 and "only kernel license and notice" in result.stderr
        (kernel / "kernel.NOTICE").write_bytes(b"notice")
        installer = binary / ("zyra.exe" if platform == "win32" else "zyra")
        installer.unlink()
        result = subprocess.run(verify, cwd=package, capture_output=True, text=True, timeout=30)
        assert result.returncode != 0 and "runtime installer" in result.stderr
        installer.write_bytes(b"installer")
        extra = "Structure/Reports" if platform == "win32" else "Structure/Workspace/local"
        (root / extra).mkdir()
        result = subprocess.run(verify, cwd=package, capture_output=True, text=True, timeout=30)
        assert result.returncode != 0
        assert "Expected only an empty Workspace" in result.stderr

    private = applications / "Structure/Reports"
    private.mkdir()
    result = subprocess.run(
        ["node", "scripts/sync-applications.js"], cwd=npm, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert "Expected only an empty Workspace" in result.stderr
    assert private.is_dir()
    assert (packages / "runtime-win32/applications" / windows_runtime).is_file()
