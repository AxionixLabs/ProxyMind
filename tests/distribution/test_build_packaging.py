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


def _sdk_origin(wheel: bytes) -> str:
    return json.dumps({"archive_info": {"hashes": {"sha256": hashlib.sha256(wheel).hexdigest()}}})


def _catalog(ops: str, bundle: build.KernelManifest) -> dict:
    return {
        "schema": 1,
        "target": build.TARGETS[ops],
        "component": "kernel",
        "releases": [{
            "version": bundle.version,
            "url": "https://downloads.invalid/kernel.zip",
            "sha256": "a" * 64,
            "manifestSha256": build.kernel_digest(ops, bundle),
            "bytes": 100,
        }],
    }


@pytest.mark.parametrize(("ops", "expected"), [
    ("darwin", "7a57de2c35e7684028ecb330a2df8b19e92713091b89c4e64b72f87455bc4c3f"),
    ("win32", "6183b99da0ccb71e866011a489e40c3c0ed95501586fccfe14d78784cea33c78"),
])
def test_verified_delivery_installs_only_sdk_and_retains_notices(tmp_path, ops, expected):
    source = tmp_path / "dist"
    root = tmp_path / "client"
    cache = root / ".cache/kernel" / ops
    manifest = _write_bundle(source, ops, "1.2.3", "a" * 40)
    bundle = build.parse_kernel_manifest(manifest)
    assert build.kernel_digest(ops, bundle) == expected
    checksum = hashlib.sha256(manifest).hexdigest()
    with (
        patch.object(build, "sys", SimpleNamespace(platform=ops, executable="python")),
        patch.object(build.importlib.metadata, "distribution") as distribution,
        patch.object(build.subprocess, "run") as install,
    ):
        sdk = distribution.return_value
        sdk.version = bundle.version
        sdk.read_text.return_value = "{}"

        def pip(command, *, check):
            assert check and "--no-index" in command and "--no-deps" in command
            staged = Path(command[-1])
            assert staged.name == bundle.wheel
            assert list(staged.parent.iterdir()) == [staged]
            sdk.read_text.return_value = _sdk_origin(staged.read_bytes())

        install.side_effect = pip
        with pytest.raises(build.AppError, match="checksum"):
            build.install_kernel(source, "0" * 64, cache)
        for name in (*build.kernel_assets(ops), "sdk/" + bundle.wheel):
            asset = source / name
            original = asset.read_bytes()
            asset.write_bytes(b"broken")
            with pytest.raises(build.AppError, match="integrity"):
                build.install_kernel(source, checksum, cache)
            asset.write_bytes(original)
        assert not cache.exists()
        install.assert_not_called()
        build.install_kernel(source, checksum, cache)
        build.install_kernel(source, checksum, cache)
        install.assert_called_once()
        assert {path.name for path in cache.iterdir()} == {"LICENSE", "NOTICE", "manifest.json"}
        assert (cache / "manifest.json").read_bytes() == manifest
        assert not (root / "schematic").exists()

        installer = tmp_path / "installer"
        installer.write_bytes(b"installer")
        environment = {"ZYRA_BIN": str(installer)}
        install.side_effect = None
        install.return_value.stdout = json.dumps(_catalog(ops, bundle))
        assert build.prepare_kernel(root, environment=environment).source == cache
        sdk.read_text.return_value = _sdk_origin(b"other")
        with pytest.raises(build.AppError, match="wheel does not match"):
            build.prepare_kernel(root, environment=environment)
        sdk.version = "0.2.0"
        with pytest.raises(build.AppError, match="agent-runtime-sdk"):
            build.prepare_kernel(root, environment=environment)
        (cache / "NOTICE").write_bytes(b"corrupt")
        with pytest.raises(build.AppError, match="integrity"):
            build.prepare_kernel(root, environment=environment)


@pytest.mark.parametrize("ops", ["win32", "darwin"])
def test_prepare_kernel_matches_selected_distribution_catalog_and_installed_sdk(tmp_path, ops):
    source = tmp_path / "Eidos" / "dist"
    root = tmp_path / "client"
    installer = tmp_path / "installer"
    installer.write_bytes(b"verified installer")
    environment = {"ZYRA_BIN": str(installer)}
    bundle = build.parse_kernel_manifest(_write_bundle(source, ops, "1.2.3", "b" * 40))
    pip_calls = []

    with (
        patch.object(build, "sys", SimpleNamespace(platform=ops, executable="python")),
        patch.object(build.importlib.metadata, "distribution") as distribution,
        patch.object(build.subprocess, "run") as run,
    ):
        sdk = distribution.return_value
        sdk.version = bundle.version
        sdk.read_text.return_value = "{}"

        def execute(command, **options):
            if command[0] == str(installer):
                assert command[1:] == ["catalog", "kernel"]
                assert options["check"] and options["timeout"] > 0
                return SimpleNamespace(stdout=json.dumps(_catalog(ops, bundle)))
            pip_calls.append(command)
            sdk.read_text.return_value = _sdk_origin(Path(command[-1]).read_bytes())

        run.side_effect = execute
        assert build.prepare_kernel(root, environment=environment).source == source
        build.prepare_kernel(root, environment=environment)
        assert len(pip_calls) == 1
        stage = tmp_path / "stage"
        _write_bundle(stage, ops, "1.2.3", "c" * 40, b"new sdk")
        environment["EIDOS_BUILD_DIST"] = str(stage)
        assert build.prepare_kernel(root, environment=environment).source == stage
        assert len(pip_calls) == 2
        assert not (root / "schematic").exists()
        (stage / "NOTICE").write_bytes(b"corrupt")
        with pytest.raises(build.AppError, match="integrity"):
            build.prepare_kernel(root, environment=environment)
        (stage / "manifest.json").unlink()
        with pytest.raises(build.AppError, match="manifest"):
            build.prepare_kernel(root, environment=environment)
        assert len(pip_calls) == 2


def test_prepare_kernel_explains_missing_bundle_and_install(tmp_path):
    with patch.object(build, "sys", SimpleNamespace(platform="darwin")):
        with pytest.raises(build.AppError, match="python build.py kernel") as error:
            build.prepare_kernel(tmp_path / "client", environment={})
        with pytest.raises(build.AppError, match="absolute"):
            build.prepare_kernel(tmp_path, environment={"EIDOS_BUILD_DIST": "relative"})
    assert str(tmp_path / "Eidos" / "dist" / "manifest.json") in str(error.value)


def test_prepare_kernel_rejects_redirected_install_before_pip(tmp_path):
    source = tmp_path / "dist"
    manifest = _write_bundle(source, "darwin", "1.2.3", "a" * 40)
    cache = tmp_path / "client/.cache/kernel"
    cache.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        cache.symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Cannot create directory symlink: {error}")
    with (
        patch.object(build, "sys", SimpleNamespace(platform="darwin")),
        patch.object(build.subprocess, "run") as pip,
        pytest.raises(build.AppError, match="Redirected SDK cache"),
    ):
        build.install_kernel(source, hashlib.sha256(manifest).hexdigest(), cache / "darwin")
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


@pytest.mark.parametrize("ops", ["darwin", "win32"])
def test_build_requires_a_matching_embedded_catalog(tmp_path, ops) -> None:
    bundle = build.parse_kernel_manifest(_write_bundle(tmp_path, ops, "1.2.3", "a" * 40))
    source = tmp_path / "installer"
    for path in (None, "zyra", str(source)):
        with pytest.raises(build.AppError, match="ZYRA_BIN"):
            build.verify_installer(ops, bundle, path)
    source.write_bytes(b"test installer")
    with patch.object(build.subprocess, "run") as run:
        for field, value in (
            ("target", "other"), ("component", "sky"), ("version", "2.0.0"),
            ("manifestSha256", "0" * 64), ("releases", []),
        ):
            catalog = _catalog(ops, bundle)
            if field in catalog:
                catalog[field] = value
            else:
                catalog["releases"][0][field] = value
            run.return_value.stdout = json.dumps(catalog)
            with pytest.raises(build.AppError, match="kernel catalog"):
                build.verify_installer(ops, bundle, str(source))
        run.return_value.stdout = json.dumps(_catalog(ops, bundle))
        assert build.verify_installer(ops, bundle, str(source)) == (
            source, hashlib.sha256(source.read_bytes()).hexdigest(),
        )


def test_macos_bundle_executables_exclude_external_tools(tmp_path) -> None:
    target = tmp_path / "Sample.app" / "Contents" / "MacOS"
    launcher = tmp_path / f"{published.COMMAND}.sh"
    assert set(build.macos_bundle_executables(target, launcher)) == {
        target / "zyra", target / published.COMMAND, target / launcher.name,
    }


def test_only_installer_native_groups_are_accepted() -> None:
    assert build.kernel_programs("darwin") == (
        "eidos-server", "agent-runtime-exec-server", "agent-runtime-code-mode-host",
    )
    assert build.kernel_programs("win32") == (
        "eidos-server.exe", "agent-runtime-exec-server.exe", "agent-runtime-code-mode-host.exe",
        "agent-command-runner.exe", "agent-windows-sandbox-setup.exe",
    )
    with pytest.raises(build.AppError, match="platform"):
        build.kernel_programs("other")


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
    source = tmp_path / "dist"
    manifest = build.parse_kernel_manifest(_write_bundle(source, "darwin", "1.2.3", "c" * 40))
    installer = tmp_path / "installer"
    installer.write_bytes(b"installer")
    runtime = build.KernelBuild(source, manifest, installer, hashlib.sha256(b"installer").hexdigest())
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
        runtime,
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
    packaged = target / const.SCHEMATIC / "kernel"
    assert {path.name for path in packaged.iterdir()} == {"kernel.LICENSE", "kernel.NOTICE"}
    assert (packaged / "kernel.LICENSE").read_bytes() == b"LICENSE"
    assert (packaged / "kernel.NOTICE").read_bytes() == b"NOTICE"
    assert (target / "zyra").read_bytes() == b"installer"
    assert (target / f"{const.APP_NAME}.sh").is_file()
    assert not compiled_extension.exists()
    assert (target / "module.so").read_bytes() == b"application"
    assert not (target / const.SCHEMATIC / "supports").exists()
    assert not provider_copy.exists()
    assert provider_extension.read_bytes() == b"provider-versioned"
    assert provider_destination.read_bytes() == b"provider-stable"
