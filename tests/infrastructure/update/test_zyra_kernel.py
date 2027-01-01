# -*- coding: utf-8 -*-

import asyncio
import hashlib
import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from agent.adapters.protocol import native_config
from agent.protocol.failures import KernelUnavailableError
from infrastructure.config.paths import ApplicationLayout
from infrastructure.update import (
    kernel,
    zyra,
)
from infrastructure.update.kernel_manifest import (
    MissingKernelManifest,
    kernel_platform,
    kernel_programs,
    local_kernel_cache,
)
from metadata import const
from tests.fixtures import public_identifiers as published


@contextmanager
def _runtime_environment(env: dict[str, str]) -> Iterator[None]:
    """只替换内核发现和安装器读取的环境，保留系统架构与用户目录探测所需的信息。"""
    runtime_os = SimpleNamespace(environ=env, access=os.access, X_OK=os.X_OK)
    with (
        patch.object(kernel, "os", runtime_os),
        patch.object(zyra, "os", runtime_os),
        patch.object(native_config, "os", runtime_os),
    ):
        yield


def _group(tmp_path: Path, digest: str = "a" * 64) -> zyra.Receipt:
    root = tmp_path / "bin" / digest[:16]
    root.mkdir(parents=True)
    names = ["eidos-server", "agent-runtime-exec-server", "agent-runtime-code-mode-host"]
    if sys.platform == "win32":
        names.extend(("agent-command-runner", "agent-windows-sandbox-setup"))
        names = [name + ".exe" for name in names]
    for name in names:
        (root / name).write_bytes(b"executable")
        (root / name).chmod(0o700)
    return zyra.Receipt(
        component="kernel", version="0.1.0", target=zyra.native_target(),
        manifestSha256=digest, root=str(root), entry=str(root / names[0]),
    )


def _process(receipt: zyra.Receipt | None) -> Mock:
    stdout = receipt.model_dump_json().encode() if receipt else b""
    return Mock(returncode=0 if receipt else 1, communicate=AsyncMock(return_value=(stdout, b"")))


@pytest.mark.anyio
async def test_packaged_clients_never_follow_foreign_install_roots(tmp_path: Path) -> None:
    installer = tmp_path / zyra.INSTALLER
    installer.write_bytes(b"installer")
    installer.chmod(0o700)
    env = {"ZYRA_INSTALL_ROOT": "/foreign", "EIDOS_INSTALL_ROOT": "/foreign", "ZYRA_BIN": "/other"}
    with (
        _runtime_environment(env),
        patch.object(zyra.sys, "executable", str(tmp_path / published.COMMAND)),
        patch.object(zyra.sys, "frozen", True, create=True),
        patch.object(asyncio, "create_subprocess_exec", return_value=_process(None)) as launch,
    ):
        assert zyra.installer_path(None) == installer
        source = zyra.RuntimeSource(installer, "kernel", zyra.native_target(), tmp_path, expected_version="0.1.0")
        assert await source.invoke("verify") is None
        assert not set(launch.await_args.kwargs["env"]).intersection(env)


@pytest.mark.anyio
async def test_managed_kernel_is_lazy_release_pinned_and_cannot_use_environment_overrides(tmp_path: Path) -> None:
    active = _group(tmp_path)
    layout = ApplicationLayout("packaged", sys.platform, tmp_path / published.COMMAND, tmp_path)
    installer = layout.root / zyra.INSTALLER
    installer.write_bytes(b"installer")
    installer.chmod(0o700)
    with (
        _runtime_environment({"EIDOS_SERVER_BIN": "ignored", "ZYRA_BIN": "ignored"}),
        patch.object(kernel, "runtimes_dir", return_value=tmp_path / "runtimes"),
        patch.object(zyra.RuntimeSource, "schedule") as updates,
        patch.object(asyncio, "create_subprocess_exec", side_effect=[
            _process(None), _process(active), _process(active),
        ]) as launch,
    ):
        runtime = native_config.NativeRuntime.discover(tmp_path, tmp_path, resolver=kernel.kernel_resolver(layout))
        launch.assert_not_called()
        config = await runtime.configure(str(tmp_path), {}, None, operation="management")
        assert config.server_bin == active.entry
        assert config.expected_version == active.version
        updates.assert_not_called()
        assert await runtime.resolve_binary(active.version) == Path(active.entry)
        updates.assert_called_once()
        pin = ("kernel", "--client", published.COMMAND, "--expected-version", active.version)
        assert [call.args for call in launch.await_args_list] == [
            (str(installer), "verify", *pin),
            (str(installer), "ensure", *pin, "--require-dynamic-tools"),
            (str(installer), "verify", *pin),
        ]


@pytest.mark.anyio
async def test_background_kernel_checks_release_before_preparing_and_activating(tmp_path: Path) -> None:
    active, candidate = _group(tmp_path), _group(tmp_path, "b" * 64)
    installer = tmp_path / zyra.INSTALLER
    installer.write_bytes(b"installer")
    installer.chmod(0o700)
    source = zyra.RuntimeSource(installer, "kernel", active.target, tmp_path / "meta", active.version)
    info = {
        "component": "kernel", "target": active.target, "currentManifestSha256": active.manifestSha256,
        "desiredManifestSha256": active.manifestSha256, "latestManifestSha256": candidate.manifestSha256,
        "latestVersion": "9.9.9", "updateAvailable": True,
    }
    with (
        patch.object(zyra.RuntimeSource, "_claim_check", return_value=True),
        patch.object(zyra.RuntimeSource, "invoke", return_value=json.dumps(info).encode()) as invoke,
    ):
        await source._refresh(active, kernel._validate_kernel)
        invoke.assert_awaited_once_with("check")
    with patch.object(asyncio, "create_subprocess_exec", side_effect=[
        _process(candidate), _process(candidate),
    ]) as launch:
        assert await source.upgrade(kernel._validate_kernel, expected=candidate.manifestSha256) == candidate
        pin = ("--expected-version", active.version, "--require-dynamic-tools")
        assert [call.args for call in launch.await_args_list] == [
            (str(installer), "prepare", "kernel", "--client", published.COMMAND, *pin),
            (str(installer), "activate", "kernel", "--client", published.COMMAND, "--candidate", candidate.manifestSha256, *pin),
        ]


@pytest.mark.anyio
@pytest.mark.parametrize("fault", ["version", "entry", "target", "digest", "missing", "extra"])
async def test_untrusted_or_unmatched_kernel_never_launches(tmp_path: Path, fault: str) -> None:
    active = _group(tmp_path)
    root = Path(active.root)
    if fault == "missing":
        next(file for file in root.iterdir() if str(file) != active.entry).unlink()
    if fault == "extra":
        (root / "shadow").touch()
    values = {
        "version": {"version": "3.0.0"}, "entry": {"entry": sys.executable},
        "target": {"target": "foreign"}, "digest": {"manifestSha256": "b" * 64},
    }.get(fault, {})
    data = active.model_copy(update=values).model_dump_json().encode()
    resolve = kernel.KernelResolver(tmp_path / zyra.INSTALLER)
    with (
        patch.object(zyra.RuntimeSource, "invoke", return_value=data) as invoke,
        patch.object(zyra.RuntimeSource, "schedule") as updates,
    ):
        with pytest.raises(ValueError):
            await resolve(active.version)
        assert invoke.await_count == 1
        updates.assert_not_called()


@pytest.mark.anyio
async def test_source_override_requires_explicit_absolute_path(tmp_path: Path) -> None:
    layout = ApplicationLayout("source", sys.platform, tmp_path / "main.py", tmp_path)
    with _runtime_environment({"EIDOS_SERVER_BIN": sys.executable}):
        runtime = native_config.NativeRuntime.discover(tmp_path, tmp_path, resolver=kernel.kernel_resolver(layout))
        assert await runtime.resolve_binary("0.1.0") == Path(sys.executable)
    with _runtime_environment({"EIDOS_SERVER_BIN": "eidos-server"}):
        with pytest.raises(ValueError, match="绝对路径"):
            native_config.NativeRuntime.discover(tmp_path, tmp_path, resolver=kernel.kernel_resolver(layout))


def _local_group(root: Path, ops: str) -> Path:
    folder = kernel_platform(ops)
    group = root / folder
    group.mkdir(parents=True)
    files = {}
    for name in kernel_programs(ops):
        content = name.encode()
        files[f"{folder}/{name}"] = {"bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        (group / name).write_bytes(content)
        (group / name).chmod(0o700)
    (root / "manifest.json").write_text(json.dumps({
        "protocolVersion": 1, "version": "0.1.0", "revision": "a" * 40, "files": files,
    }))
    return group / kernel_programs(ops)[0]


@pytest.mark.anyio
@pytest.mark.parametrize("ops", ["darwin", "win32"])
@pytest.mark.parametrize("location", ["sibling", "cache"])
async def test_offline_kernel_is_bound_to_application_and_rechecked(tmp_path, ops, location):
    app = tmp_path / "client"
    layout = ApplicationLayout("source", ops, app / "entry", app)
    directory = {
        "sibling": tmp_path / "Eidos/dist",
        "cache": local_kernel_cache(app, ops),
    }[location]
    expected = _local_group(directory, ops)
    with (
        patch.object(kernel, "sys", SimpleNamespace(platform=ops)),
        patch.object(zyra, "sys", SimpleNamespace(platform=ops, modules=sys.modules, executable=sys.executable)),
        _runtime_environment({}),
        patch.object(kernel, "native_target", return_value="darwin-arm64" if ops == "darwin" else "win32-x64"),
        patch.object(kernel, "macos_path_has_quarantine", return_value=False),
        patch.object(zyra.RuntimeSource, "invoke") as invoke,
        patch.object(zyra.RuntimeSource, "schedule") as updates,
    ):
        resolve = kernel.kernel_resolver(layout)
        assert resolve is not None
        assert await resolve("0.1.0") == expected
        with pytest.raises(ValueError, match="版本"):
            await resolve("0.1.1")
        helper = expected.parent / kernel_programs(ops)[1]
        helper.write_bytes(b"corrupt")
        with pytest.raises(ValueError, match="运行时文件校验失败") as failure:
            await resolve("0.1.0")
        assert "integrity" in str(failure.value.__cause__)
        assert str(helper) not in str(failure.value)
        invoke.assert_not_called()
        updates.assert_not_called()


@pytest.mark.anyio
async def test_missing_manifest_keeps_diagnostic_path_out_of_user_message(tmp_path):
    resolver = kernel.KernelResolver(tmp_path / "unused", tmp_path)
    with patch.object(kernel, "observe_exception") as diagnostic:
        with pytest.raises(KernelUnavailableError) as failure:
            await resolver("0.1.0")
    assert str(failure.value) == "缺少运行时清单，请运行 python build.py。"
    cause = failure.value.__cause__
    assert isinstance(cause, MissingKernelManifest)
    assert str(tmp_path / "manifest.json") in str(cause)
    diagnostic.assert_called_once_with("kernel.local.verification_failed", cause, directory=str(tmp_path))


@pytest.mark.anyio
async def test_invalid_sibling_manifest_never_falls_back_to_cached_files(tmp_path):
    app = tmp_path / "client"
    layout = ApplicationLayout("source", "darwin", app / "main.py", app)
    _local_group(local_kernel_cache(app, "darwin"), "darwin")
    sibling = tmp_path / "Eidos/dist"
    sibling.mkdir(parents=True)
    (sibling / "manifest.json").write_bytes(b"not a manifest")
    with (
        patch.object(kernel, "sys", SimpleNamespace(platform="darwin")),
        _runtime_environment({}),
        patch.object(zyra.RuntimeSource, "invoke") as invoke,
    ):
        resolve = kernel.kernel_resolver(layout)
        assert resolve is not None
        with pytest.raises(ValueError, match="运行时文件校验失败") as failure:
            await resolve("0.1.0")
        assert str(failure.value.__cause__) == "Invalid runtime manifest"
        invoke.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("present", [True, False])
async def test_managed_installation_failure_never_selects_a_local_group(tmp_path, present):
    layout = ApplicationLayout("packaged", "darwin", tmp_path / "entry", tmp_path)
    _local_group(tmp_path / const.SCHEMATIC / const.KERNEL, "darwin")
    if present:
        (tmp_path / zyra.INSTALLER).touch()
    with (
        patch.object(kernel, "_local_entry") as local,
        pytest.raises(ValueError),
    ):
        resolve = kernel.kernel_resolver(layout)
        assert resolve is not None
        await resolve("0.1.0")
    local.assert_not_called()
