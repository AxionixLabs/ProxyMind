# -*- coding: utf-8 -*-

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    patch,
)

import pytest

import build
from metadata import const
from tests.fixtures import public_identifiers as published


def _write_bundle(source, ops, version, revision, wheel_data=b"sdk"):
    wheel = f"agent_runtime_sdk-{version}-py3-none-any.whl"
    files = {}
    for name in (*build.kernel_assets(ops), "sdk/" + wheel):
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = wheel_data if name == "sdk/" + wheel else name.encode()
        path.write_bytes(data)
        files[name] = {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    manifest = json.dumps({
        "protocolVersion": 1, "version": version,
        "revision": revision, "files": files,
    }).encode()
    (source / "manifest.json").write_bytes(manifest)
    return manifest


@pytest.mark.parametrize(("version", "revision"), [
    ("0.1.0", "a" * 40),
    ("1.2.3", "b" * 40),
])
def test_kernel_install_checks_all_files_before_replacement(tmp_path, version, revision):
    source = tmp_path / "dist"
    target = tmp_path / "schematic" / "kernel" / "macos"
    target.mkdir(parents=True)
    binary = target / "eidos-server"
    binary.write_bytes(b"previous")
    manifest = _write_bundle(source, "darwin", version, revision)
    wheel = f"agent_runtime_sdk-{version}-py3-none-any.whl"
    checksum = hashlib.sha256(manifest).hexdigest()
    with patch.object(build.sys, "platform", "darwin"), patch.object(build.subprocess, "run") as install:
        with pytest.raises(build.AppError, match="checksum"):
            build.install_kernel(source, "0" * 64, target)
        (source / "NOTICE").write_bytes(b"broken")
        with pytest.raises(build.AppError, match="integrity"):
            build.install_kernel(source, checksum, target)
        assert binary.read_bytes() == b"previous"
        install.assert_not_called()
        (source / "NOTICE").write_bytes(b"NOTICE")
        build.install_kernel(source, checksum, target)
    install.assert_called_once()
    assert "--no-index" in install.call_args.args[0]
    assert Path(install.call_args.args[0][-1]).name == wheel
    assert binary.read_bytes() == b"macos-arm64/eidos-server"
    assert (target / "kernel.NOTICE").read_bytes() == b"NOTICE"
    assert (target / "kernel.LICENSE").read_bytes() == b"LICENSE"
    assert (target / "manifest.json").read_bytes() == manifest
    with patch.object(build.importlib.metadata, "distribution") as distribution:
        sdk = distribution.return_value
        sdk.version = version
        digest = hashlib.sha256((source / "sdk" / wheel).read_bytes()).hexdigest()
        sdk.read_text.return_value = json.dumps({"archive_info": {"hashes": {"sha256": digest}}})
        build.validate_kernel_assets("darwin", target)
        build.validate_kernel_assets("darwin", target)
        sdk.read_text.return_value = json.dumps({"archive_info": {"hashes": {"sha256": "0" * 64}}})
        with pytest.raises(build.AppError, match="wheel does not match"):
            build.validate_kernel_assets("darwin", target)
        binary.write_bytes(b"corrupt")
        with pytest.raises(build.AppError, match="integrity"):
            build.validate_kernel_assets("darwin", target)
    install.assert_called_once()


@pytest.mark.parametrize(("ops", "platform_dir"), [("win32", "windows"), ("darwin", "macos")])
def test_prepare_kernel_syncs_sibling_and_reuses_verified_install(tmp_path, ops, platform_dir):
    root = tmp_path / "client"
    source = tmp_path / "Eidos" / "dist"
    target = root / const.SCHEMATIC / const.KERNEL / platform_dir
    first = _write_bundle(source, ops, "1.2.3", "a" * 40)
    with (
        patch.object(build, "sys", SimpleNamespace(platform=ops, executable="python")),
        patch.object(build.importlib.metadata, "distribution") as distribution,
        patch.object(build.subprocess, "run") as pip,
    ):
        sdk = distribution.return_value
        sdk.version = "1.2.3"

        def install(command, *, check):
            digest = hashlib.sha256(Path(command[-1]).read_bytes()).hexdigest()
            sdk.read_text.return_value = json.dumps({"archive_info": {"hashes": {"sha256": digest}}})

        pip.side_effect = install
        build.prepare_kernel(root)
        assert (target / "manifest.json").read_bytes() == first
        for name in build.kernel_programs(ops):
            assert (target / name).is_file()
        build.prepare_kernel(root)
        pip.assert_called_once()

        second = _write_bundle(source, ops, "1.2.3", "b" * 40, b"new sdk")
        build.prepare_kernel(root)
        assert (target / "manifest.json").read_bytes() == second
        assert pip.call_count == 2
        sdk.read_text.return_value = "{}"
        build.prepare_kernel(root)
        assert pip.call_count == 3

        (source / "NOTICE").write_bytes(b"corrupt")
        with pytest.raises(build.AppError, match="integrity"):
            build.prepare_kernel(root)
        (source / "manifest.json").write_bytes(b"bad json")
        with pytest.raises(build.AppError, match="Invalid runtime manifest"):
            build.prepare_kernel(root)
        assert (target / "manifest.json").read_bytes() == second
        source.rename(tmp_path / "offline")
        build.prepare_kernel(root)
        assert pip.call_count == 3


def test_prepare_kernel_explains_missing_bundle_and_install(tmp_path):
    with patch.object(build, "sys", SimpleNamespace(platform="darwin")):
        with pytest.raises(build.AppError, match="python build.py kernel") as error:
            build.prepare_kernel(tmp_path / "client")
    assert str(tmp_path / "Eidos" / "dist" / "manifest.json") in str(error.value)


def test_prepare_kernel_rejects_redirected_install_before_pip(tmp_path):
    root = tmp_path.resolve() / "client"
    _write_bundle(root.parent / "Eidos" / "dist", "darwin", "1.2.3", "a" * 40)
    schematic = root / const.SCHEMATIC
    schematic.mkdir(parents=True)
    outside = root.parent / "outside"
    outside.mkdir()
    try:
        (schematic / const.KERNEL).symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Cannot create directory symlink: {error}")
    with (
        patch.object(build, "sys", SimpleNamespace(platform="darwin")),
        patch.object(build.subprocess, "run") as pip,
        pytest.raises(build.AppError, match="内核目录"),
    ):
        build.prepare_kernel(root)
    pip.assert_not_called()
    assert not list(outside.iterdir())


@pytest.mark.parametrize(("change", "error"), [
    ({"protocolVersion": 2}, "protocol"),
    ({"protocolVersion": True}, "protocol"),
    ({"revision": "abc1234"}, "revision"),
    ({"revision": None}, "revision"),
    ({"version": "../1.2.3"}, "version"),
    ({"version": "1.2.4"}, "wheel"),
])
def test_invalid_kernel_manifest_fails_before_install(tmp_path, change, error):
    manifest = json.dumps({
        "protocolVersion": 1, "version": "1.2.3", "revision": "a" * 40,
        "files": {"sdk/agent_runtime_sdk-1.2.3-py3-none-any.whl": {"bytes": 1, "sha256": "0" * 64}},
        **change,
    }).encode()
    (tmp_path / "manifest.json").write_bytes(manifest)
    with pytest.raises(build.AppError, match=error):
        build.install_kernel(tmp_path, hashlib.sha256(manifest).hexdigest(), tmp_path / "target")
    assert not (tmp_path / "target").exists()


async def _empty_stream():
    if False:
        yield b""


class _CompletedTransport:
    def __init__(self) -> None:
        self.stdout = _empty_stream()
        self.stderr = _empty_stream()

    async def wait(self) -> None:
        return None


@pytest.mark.anyio
async def test_macos_bundle_assets_remove_quarantine_and_limit_chmod(
    monkeypatch,
    tmp_path,
) -> None:
    bundle = tmp_path / "Sample.app"
    executable = bundle / "Contents" / "MacOS" / published.COMMAND
    document = bundle / "Contents" / "Resources" / "README.md"
    executable.parent.mkdir(parents=True)
    document.parent.mkdir(parents=True)
    executable.write_bytes(b"binary")
    document.write_text("documentation", encoding="utf-8")

    removed_roots = []
    permission_updates: list[tuple[Path, int]] = []

    def remove_quarantine(root) -> None:
        removed_roots.append(root)

    def record_chmod(path: Path, mode: int) -> None:
        permission_updates.append((path, mode))

    monkeypatch.setattr(
        build,
        "remove_macos_quarantine_tree",
        remove_quarantine,
    )
    monkeypatch.setattr(Path, "chmod", record_chmod)

    await build.prepare_macos_bundle_assets(
        "darwin",
        bundle,
        (executable,),
    )

    assert removed_roots == [bundle]
    assert permission_updates == [(executable, 0o755)]


@pytest.mark.anyio
async def test_macos_bundle_assets_reject_missing_executable(tmp_path) -> None:
    bundle = tmp_path / "Sample.app"
    bundle.mkdir()
    missing = bundle / "Contents" / "MacOS" / published.COMMAND

    with pytest.raises(build.AppError, match="macOS 可执行文件缺失"):
        await build.prepare_macos_bundle_assets(
            "darwin",
            bundle,
            (missing,),
        )


@pytest.mark.anyio
async def test_macos_bundle_assets_skip_other_platforms(
    monkeypatch,
    tmp_path,
) -> None:
    def unexpected_quarantine_removal(_root) -> None:
        raise AssertionError("macOS quarantine cleanup must not run")

    monkeypatch.setattr(
        build,
        "remove_macos_quarantine_tree",
        unexpected_quarantine_removal,
    )

    await build.prepare_macos_bundle_assets(
        "win32",
        tmp_path / "missing-app",
        (tmp_path / "missing-executable",),
    )


@pytest.mark.parametrize(("ops", "name"), (("win32", "zyra.exe"), ("darwin", "zyra")))
def test_packaging_uses_only_explicit_installer(tmp_path, ops, name) -> None:
    source, target = tmp_path / "release", tmp_path / "app"
    assert not build.installer_dependency(ops, target, None)
    for path in ("zyra", str(source)):
        with pytest.raises(build.AppError, match="ZYRA_BIN"):
            build.installer_dependency(ops, target, path)
    source.write_bytes(b"test installer")
    assert build.installer_dependency(ops, target, str(source)) == [(source, target / name)]


def test_macos_bundle_executables_include_all_routed_tools(tmp_path) -> None:
    target = tmp_path / "Sample.app" / "Contents" / "MacOS"
    launcher = tmp_path / f"{published.COMMAND}.sh"

    executable_paths = set(build.macos_bundle_executables(target, launcher))
    supports = target / const.SCHEMATIC / const.SUPPORTS / "macos"

    assert {
        supports / folder_name / command_name
        for folder_name, command_name in build.SHELL_TOOL_LAYOUT.values()
    } <= executable_paths
    assert supports / "ast-grep" / "sg" in executable_paths
    assert target / "schematic" / "kernel" / "macos" / "eidos-server" in executable_paths
    assert supports / "eidos-server" not in executable_paths
    assert (
        supports / published.MACOS_SERVICE_BUNDLE / "Contents" / "MacOS" / published.SERVICE_COMPONENT
    ) not in executable_paths
    assert all("sandbox" not in path.relative_to(target).parts for path in executable_paths)


def test_local_runtime_requires_matching_sdk_and_binary(tmp_path, monkeypatch) -> None:
    with pytest.raises(build.AppError, match="eidos-server"):
        build.validate_kernel_assets("darwin", tmp_path)
    (tmp_path / "eidos-server").write_bytes(b"host")
    with pytest.raises(build.AppError, match="manifest"):
        build.validate_kernel_assets("darwin", tmp_path)
    files = {}
    for name, filename in build.kernel_assets("darwin").items():
        (tmp_path / filename).write_bytes(b"host")
        files[name] = {"bytes": 4, "sha256": hashlib.sha256(b"host").hexdigest()}
    files["sdk/agent_runtime_sdk-1.2.3-py3-none-any.whl"] = {"bytes": 1, "sha256": "0" * 64}
    (tmp_path / "manifest.json").write_text(json.dumps({
        "protocolVersion": 1, "version": "1.2.3",
        "revision": "c" * 40, "files": files,
    }))
    monkeypatch.setattr(build.importlib.metadata, "distribution", lambda name: SimpleNamespace(version="0.2.0"))
    with pytest.raises(build.AppError, match="agent-runtime-sdk"):
        build.validate_kernel_assets("darwin", tmp_path)


def test_windows_uses_only_kernel_sandbox_helpers() -> None:
    assert build.kernel_programs("win32") == (
        "eidos-server.exe", "agent-command-runner.exe", "agent-windows-sandbox-setup.exe",
    )


@pytest.mark.anyio
async def test_extensions_are_normalized_without_bundling_service(
        monkeypatch,
        tmp_path,
) -> None:
    app = tmp_path / "artifacts/client"
    source_bundle = app / f"{const.APP_NAME}.app"
    target = source_bundle / "Contents" / "MacOS"
    target.mkdir(parents=True)

    compiled_extension = target / "module.cpython-311-darwin.so"
    compiled_extension.write_bytes(b"application")

    schematic = tmp_path / const.SCHEMATIC
    resources = schematic / "resources"
    supports = schematic / "supports" / "macos"
    skills = schematic / "skills"
    launcher = resources / "automation" / "launch.sh"
    provider_root = supports / published.MACOS_SERVICE_BUNDLE / "Contents" / "MacOS"

    launcher.parent.mkdir(parents=True)
    skills.mkdir(parents=True)
    kernel = schematic / "kernel" / "macos"
    kernel.mkdir(parents=True)
    for name in build.kernel_assets("darwin").values():
        (kernel / name).write_bytes(b"installed")
    (kernel / "manifest.json").write_text("{}")
    (kernel / "unrelated").write_bytes(b"extra")
    provider_root.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")

    provider_extension = provider_root / "module.cpython-311-darwin.so"
    provider_destination = provider_root / "module.so"
    provider_extension.write_bytes(b"provider-versioned")
    provider_destination.write_bytes(b"provider-stable")

    renamed_bundle = app / f"{const.APP_DESC}.app"
    packaging_result = (
        "darwin",
        app,
        tmp_path,
        target,
        (source_bundle, renamed_bundle),
        ["python", "-m", "nuitka"],
        (launcher, target / f"{const.APP_NAME}.sh"),
        ["file", str(renamed_bundle / "Contents" / "MacOS" / const.APP_NAME)],
        "macos",
    )

    provider_copy = target / const.SCHEMATIC / "supports" / "macos" / published.MACOS_SERVICE_BUNDLE
    observations: list[bool] = []
    normalize_extensions = build.rename_so_files

    async def observe_normalization(ops, output) -> None:
        observations.append(provider_copy.exists())
        await normalize_extensions(ops, output)

    monkeypatch.setattr(build, "packaging", AsyncMock(return_value=packaging_result))
    monkeypatch.setattr(build, "rename_so_files", observe_normalization)
    monkeypatch.setattr(build, "rename_sensitive", AsyncMock())
    monkeypatch.setattr(build, "prepare_macos_bundle_assets", AsyncMock())
    monkeypatch.setattr(build, "edit_plist_fields", AsyncMock())
    monkeypatch.setattr(build, "report_binary_info", AsyncMock())
    monkeypatch.setattr(build.Terminal, "cmd_link", AsyncMock(return_value=_CompletedTransport()))

    await build.post_build()

    assert observations == [False]
    assert not (target / const.SCHEMATIC / "sandbox").exists()
    packaged = target / const.SCHEMATIC / "kernel" / "macos"
    assert {path.name for path in packaged.iterdir()} == {"eidos-server", "kernel.LICENSE", "kernel.NOTICE"}
    assert (packaged / "eidos-server").read_bytes() == b"installed"
    assert (target / f"{const.APP_NAME}.sh").is_file()
    assert not compiled_extension.exists()
    assert (target / "module.so").read_bytes() == b"application"
    assert not provider_copy.exists()
    assert provider_extension.read_bytes() == b"provider-versioned"
    assert provider_destination.read_bytes() == b"provider-stable"


@pytest.mark.parametrize("bundle", [published.MACOS_SERVICE_BUNDLE, published.WINDOWS_SERVICE_DIRECTORY])
@pytest.mark.parametrize("present", [True, False])
def test_copy_supports_keeps_only_bundled_tools(tmp_path: Path, bundle: str, present: bool) -> None:
    source = tmp_path / "supports"
    source.mkdir()
    (source / "tool").write_bytes(b"bundled")
    for platform in ("darwin", "win32"):
        for name in build.kernel_assets(platform).values():
            (source / name).write_bytes(b"stale")
    if present:
        (source / bundle).mkdir()
    target = tmp_path / "target"
    build.copy_supports(source, target)
    assert list(target.iterdir()) == [target / "tool"]
    assert (source / bundle).exists() == present
