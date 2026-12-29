# -*- coding: utf-8 -*-

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from agent.adapters.protocol.native_config import NativeRuntime
from infrastructure.config.paths import ApplicationLayout
from infrastructure.update import (
    kernel,
    zyra,
)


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
        patch.object(zyra.os, "environ", env),
        patch.object(zyra.sys, "executable", str(tmp_path / "mind")),
        patch.object(zyra.sys, "frozen", True, create=True),
        patch.object(asyncio, "create_subprocess_exec", return_value=_process(None)) as launch,
    ):
        assert zyra.installer_path(None) == installer
        source = zyra.RuntimeSource(installer, "kernel", zyra.native_target(), tmp_path, expected_version="0.1.0")
        assert await source.invoke("verify") is None
        assert not set(launch.await_args.kwargs["env"]).intersection(env)


@pytest.mark.anyio
async def test_managed_kernel_is_lazy_sdk_pinned_and_cannot_use_environment_overrides(tmp_path: Path) -> None:
    sdk = pytest.importorskip("agent_runtime")
    active = _group(tmp_path)
    layout = ApplicationLayout("packaged", sys.platform, tmp_path / "mind", tmp_path)
    installer = layout.root / zyra.INSTALLER
    installer.write_bytes(b"installer")
    installer.chmod(0o700)
    with (
        patch.object(kernel.os, "environ", {"EIDOS_SERVER_BIN": "ignored", "ZYRA_BIN": "ignored"}),
        patch.object(sdk, "__version__", active.version),
        patch.object(kernel, "version", return_value=active.version),
        patch.object(zyra.RuntimeSource, "schedule") as updates,
        patch.object(asyncio, "create_subprocess_exec", side_effect=[
            _process(None), _process(active), _process(active),
        ]) as launch,
    ):
        runtime = NativeRuntime.discover(tmp_path, tmp_path, resolver=kernel.kernel_resolver(layout))
        launch.assert_not_called()
        config = await runtime.configure(str(tmp_path), {}, None, operation="management")
        assert config.server_bin == active.entry
        assert config.expected_version == active.version
        updates.assert_not_called()
        assert await runtime.resolve_binary(active.version) == Path(active.entry)
        updates.assert_called_once()
        pin = ("kernel", "--client", "mind", "--expected-version", active.version)
        assert [call.args for call in launch.await_args_list] == [
            (str(installer), "verify", *pin),
            (str(installer), "ensure", *pin, "--require-dynamic-tools"),
            (str(installer), "verify", *pin),
        ]


@pytest.mark.anyio
async def test_background_kernel_checks_sdk_before_preparing_and_activating(tmp_path: Path) -> None:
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
            (str(installer), "prepare", "kernel", "--client", "mind", *pin),
            (str(installer), "activate", "kernel", "--client", "mind", "--candidate", candidate.manifestSha256, *pin),
        ]


@pytest.mark.anyio
@pytest.mark.parametrize("fault", ["sdk", "version", "entry", "target", "digest", "missing", "extra"])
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
    resolve = kernel.KernelResolver(tmp_path / zyra.INSTALLER, True)
    with (
        patch.object(kernel, "version", return_value="9.9.9" if fault == "sdk" else active.version),
        patch.object(zyra.RuntimeSource, "invoke", return_value=data) as invoke,
        patch.object(zyra.RuntimeSource, "schedule") as updates,
    ):
        with pytest.raises(ValueError):
            await resolve(active.version)
        assert invoke.await_count == (0 if fault == "sdk" else 1)
        updates.assert_not_called()


@pytest.mark.anyio
async def test_source_override_requires_explicit_absolute_path(tmp_path: Path) -> None:
    layout = ApplicationLayout("source", sys.platform, tmp_path / "main.py", tmp_path)
    with patch.object(kernel.os, "environ", {"EIDOS_SERVER_BIN": sys.executable}):
        runtime = NativeRuntime.discover(tmp_path, tmp_path, resolver=kernel.kernel_resolver(layout))
        assert await runtime.resolve_binary("0.1.0") == Path(sys.executable)
    with patch.object(kernel.os, "environ", {"EIDOS_SERVER_BIN": "eidos-server"}):
        with pytest.raises(ValueError, match="绝对路径"):
            NativeRuntime.discover(tmp_path, tmp_path, resolver=kernel.kernel_resolver(layout))
