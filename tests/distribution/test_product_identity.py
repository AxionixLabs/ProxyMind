# -*- coding: utf-8 -*-

import ast
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from metadata import const
from tests.fixtures import public_identifiers as published
from website.docs.scripts.sync_docs import render_site_metadata


def _copy_metadata(repository_root: Path, tmp_path: Path, **replacements: str) -> None:
    """只改隔离副本中的指定字面量，重新求值全部派生常量。"""
    metadata = tmp_path / "metadata"
    metadata.mkdir()
    (metadata / "__init__.py").touch()
    source = repository_root / "metadata" / "const.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            field = node.targets[0].id
            if field in replacements:
                node.value = ast.Constant(replacements.pop(field))
    assert not replacements
    (metadata / "const.py").write_text(ast.unparse(tree), encoding="utf-8")


@pytest.fixture
def renamed_product(repository_root: Path, tmp_path: Path) -> Path:
    _copy_metadata(repository_root, tmp_path, APP_DESC="North & South", APP_CN="南北", APP_VERSION="9.8.7")
    return tmp_path


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is unavailable")
@pytest.mark.parametrize("change_command,change_scope", [(False, False), (False, True), (True, False), (True, True)])
def test_sync_updates_public_examples_and_packages_together(
    repository_root: Path, tmp_path: Path, change_command: bool, change_scope: bool,
) -> None:
    command = "sample-cli" if change_command else published.COMMAND
    scope = "@example" if change_scope else published.NPM_SCOPE
    _copy_metadata(
        repository_root, tmp_path, APP_DESC="North & South", APP_CN="南北",
        APP_NAME=command, NPM_SCOPE=scope,
    )
    npm = tmp_path / "npm"
    shutil.copytree(
        repository_root / "npm", npm,
        ignore=shutil.ignore_patterns("node_modules", "applications", "*.tgz"),
    )
    for folder in ("", "docs", "sidecars/helix", "website/docs/src/content/docs"):
        (tmp_path / folder).mkdir(exist_ok=True, parents=True)
        for page in (repository_root / folder).glob("*.md"):
            shutil.copyfile(page, tmp_path / folder / page.name)
    sentinel = tmp_path / "docs/example.md"
    original = f"{published.COMMAND} [link](https://example.org/{published.COMMAND}) `{published.COMMAND}-helper`"
    sentinel.write_text(original, encoding="utf-8")
    readme = tmp_path / "README.md"
    before = readme.read_bytes()
    sync = ["node", "scripts/product.js"]
    check = [*sync, "--check"]
    assert subprocess.run(check, cwd=npm, capture_output=True, timeout=20).returncode != 0
    assert readme.read_bytes() == before
    subprocess.run(sync, cwd=npm, check=True, timeout=20)
    subprocess.run(check, cwd=npm, check=True, timeout=20)
    assert sentinel.read_text(encoding="utf-8") == original
    lines = readme.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# North & South · 南北"
    if not change_command and not change_scope:
        assert lines[1:] == before.decode("utf-8").splitlines()[1:]
    for page in tmp_path.rglob("*.md"):
        if page == sentinel:
            continue
        body = page.read_text(encoding="utf-8").casefold()
        if change_command:
            assert published.COMMAND not in body, page
        if change_scope:
            assert published.NPM_SCOPE[1:] not in body, page
    package = f"{scope}/{command}"
    launcher = json.loads((npm / "packages/launcher/package.json").read_text(encoding="utf-8"))
    assert launcher["name"] == package and launcher["bin"] == {command: "bin/cli.js"}
    assert launcher["optionalDependencies"] == {
        f"{package}-{platform}": const.APP_VERSION for platform in ("win32", "darwin")
    }
    for platform in ("win32", "darwin"):
        manifest = npm / f"packages/runtime-{platform}/package.json"
        assert json.loads(manifest.read_text(encoding="utf-8"))["name"] == f"{package}-{platform}"
    assert f"`~/.{command}/config.toml`" in readme.read_text(encoding="utf-8")
    assert f"`{command.upper()}_HOME`" in readme.read_text(encoding="utf-8")
    assert f"`{command.upper()}_CLOUD_TOKEN`" in (tmp_path / "docs/cloud.md").read_text(encoding="utf-8")
    assert f"npm install -g {package}" in readme.read_text(encoding="utf-8")
    assert f"{scope[1:]}-{command}-darwin-<版本>.tgz" in (npm / "PUBLISHING.md").read_text(encoding="utf-8")
    state = tmp_path / "custom state"
    script = "import {stateHome} from './packages/launcher/lib/paths.js'; console.log(stateHome());"
    result = subprocess.check_output(
        ["node", "--input-type=module", "--eval", script], cwd=npm, timeout=20,
        env={**os.environ, f"{command.upper()}_STATE_HOME": str(state)}, text=True,
    )
    assert result.strip() == str(state)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS launcher")
def test_bundle_launcher_uses_its_installed_name(repository_root: Path, tmp_path: Path) -> None:
    folder = tmp_path / "North & South.app/Contents/MacOS"
    folder.mkdir(parents=True)
    launcher = folder / "sample-cli.sh"
    shutil.copyfile(repository_root / "schematic/resources/automation/launch.sh", launcher)
    launcher.with_suffix("").symlink_to(sys.executable)
    (tmp_path / "osascript").symlink_to("/bin/echo")
    result = subprocess.check_output(
        ["/bin/bash", launcher], text=True, timeout=10,
        env={**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin"},
    )
    assert result.strip() == f"- {launcher.with_suffix('')}"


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
from frontends.tui.adapters.application import _intro_block
from infrastructure.config import paths
from protocol.transport import auth
from tests.fixtures import public_identifiers as published

assert const.APP_DESC == "North & South"
assert const.APP_CN == "南北"
parser = create_cli_parser()
assert parser.prog == published.COMMAND
assert "North & South CLI" in parser.format_help()
assert "".join(text for _, text in _intro_block().fragments) == ">_ North & South (v9.8.7)"
assert paths.CONFIG_HOME_ENV == published.CONFIG_HOME_ENV
assert paths.STATE_HOME_ENV == published.STATE_HOME_ENV
assert paths.SOURCE_ENTRY_NAME == "main.py"
assert paths.default_state_home(environment={}, user_home=Path.cwd()) == Path.cwd() / published.DEFAULT_HOME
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
        patch.object(build, "find_site_packages", return_value=Path.cwd()),
        patch.object(build, "check_architecture"),
        patch.object(build, "find_vcvars64", return_value="vcvars64.bat"),
        patch.object(build, "find_dumpbin", return_value="dumpbin"),
        patch.object(build.Terminal, "cmd_line", return_value=""),
    ):
        result = asyncio.run(build.packaging())
    rename, flags = result[4:6]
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
    assert all(f"--nofollow-import-to={module}" in flags for module in ("boto3", "botocore", "s3transfer"))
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
    assert {line.split('"')[1] for line in installer.splitlines() if line.startswith("Source:")} == {
        r"artifacts\client\{#MyAppBatName}", r"artifacts\client\{#MyEngineName}\*",
    }
    launchers = repository_root / "schematic/resources/automation"
    windows = (launchers / "launch.bat").read_text(encoding="utf-8")
    assert rf"%~dp0ClientRuntime\{published.WINDOWS_EXECUTABLE}" in windows.replace("%~n0", published.COMMAND)
    for stage in ("before", "after"):
        text = (output / f"app_{stage}.txt").read_text(encoding="utf-8-sig")
        assert "North & South :: 南北" in text
        if stage == "after":
            assert f"`{published.COMMAND}`" in text
    render_site_metadata(renamed_product, renamed_product / "website")
    data = renamed_product / "website/src/generated/product.json"
    assert json.loads(data.read_text(encoding="utf-8")) == {
        "name": "North & South", "nameZh": "南北", "year": const.APP_YEAR, "author": const.AUTHOR,
        "origin": const.DOCS_ORIGIN, "command": published.COMMAND, "npmScope": const.NPM_SCOPE,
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
        Path("North & South.app/Contents/MacOS") / f"{published.COMMAND}.sh",
        windows_runtime,
        published.WINDOWS_LAUNCHER,
    ):
        path = applications / entry
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    for root in (applications, applications / "North & South.app/Contents"):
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
        ("darwin", Path("ClientRuntime") / published.COMMAND),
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
        root = package / "applications"
        if platform == "darwin":
            assert list(root.iterdir()) == [root / "ClientRuntime"]
            assert not (root / "ClientRuntime" / f"{published.COMMAND}.sh").exists()
        optional = (
            root / "ClientRuntime/schematic/supports/macos" / published.MACOS_SERVICE_BUNDLE
            if platform == "darwin"
            else root / "ClientRuntime/schematic/supports/windows" / published.WINDOWS_SERVICE_DIRECTORY
        )
        optional.mkdir(parents=True)
        result = subprocess.run(verify, cwd=package, capture_output=True, text=True, timeout=30)
        assert result.returncode != 0
        assert "External tools must not be bundled" in result.stderr
        shutil.rmtree(optional.parents[1])
        binary = root / target.parent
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
        (root / "Reports").mkdir()
        result = subprocess.run(verify, cwd=package, capture_output=True, text=True, timeout=30)
        assert result.returncode != 0
        assert "Unexpected application entry" in result.stderr

    (applications / "Reports").mkdir()
    private = applications / "North & South.app/Contents/Reports"
    private.mkdir()
    result = subprocess.run(
        ["node", "scripts/sync-applications.js"], cwd=npm, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert "Unexpected application entry" in result.stderr
    assert private.is_dir()
    assert not (packages / "runtime-win32/applications/Reports").exists()
    assert (packages / "runtime-win32/applications" / windows_runtime).is_file()
