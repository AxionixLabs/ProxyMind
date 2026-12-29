import asyncio
import hashlib
import json
import platform
import sys
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    Mock,
    call,
    patch,
)

import pytest

from agent.ports.javascript import (
    JavaScriptExecutionError,
    JavaScriptFailureKind,
)
from infrastructure.sidecars.javascript import bundle
from infrastructure.update import zyra


def _receipt(tmp_path: Path, protocol: int = 1) -> dict[str, str]:
    arch = "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x64"
    contents = b"worker"
    manifest = json.dumps({
        "version": "0.1.0",
        "platform": sys.platform, "arch": arch,
        "node_modules": "bin/node_modules",
        "node_path": bundle.NODE,
        "mcp_entry": bundle.ENTRY,
        "node_repl": {"protocol": protocol, "worker": bundle.WORKER},
        "files": {
            bundle.NODE: hashlib.sha256(b"node").hexdigest(),
            bundle.ENTRY: hashlib.sha256(b"entry").hexdigest(),
            bundle.WORKER: hashlib.sha256(contents).hexdigest(),
        },
    }).encode()
    digest = hashlib.sha256(manifest).hexdigest()
    root = tmp_path / "runtimes" / "cua_node" / digest[:16]
    (root / bundle.NODE).parent.mkdir(parents=True)
    (root / bundle.WORKER).parent.mkdir(parents=True)
    (root / bundle.ENTRY).parent.mkdir(parents=True)
    (root / bundle.NODE).write_bytes(b"node")
    (root / bundle.NODE).chmod(0o700)
    (root / bundle.ENTRY).write_bytes(b"entry")
    (root / bundle.WORKER).write_bytes(contents)
    (root / "manifest.json").write_bytes(manifest)
    return {
        "component": "sky", "target": f"{sys.platform}-{arch}", "version": "0.1.0",
        "root": str(root), "node": str(root / bundle.NODE), "entry": str(root / bundle.ENTRY),
        "manifestSha256": digest,
    }


@pytest.mark.anyio
async def test_only_first_use_can_install_and_bad_receipts_do_not_trigger_install(tmp_path: Path) -> None:
    installer = tmp_path / zyra.INSTALLER
    installer.touch(mode=0o700)
    installer.write_bytes(b"test installer")
    receipt = _receipt(tmp_path)
    payload = json.dumps(receipt).encode()
    with (
        patch.object(zyra.RuntimeSource, "invoke", side_effect=[None, None, payload, payload, b"{}"]) as invoke,
        patch.object(zyra.RuntimeSource, "schedule") as schedule,
    ):
        with pytest.raises(JavaScriptExecutionError) as unavailable:
            await bundle.resolve_bundle(installer, install=False)
        assert unavailable.value.kind == JavaScriptFailureKind.UNAVAILABLE
        result = await bundle.resolve_bundle(installer, install=True)
        assert result.node == Path(receipt["node"])
        assert result.worker == Path(receipt["root"]) / bundle.WORKER
        schedule.assert_not_called()
        assert await bundle.resolve_bundle(installer, install=True) == result
        schedule.assert_called_once()
        with pytest.raises(JavaScriptExecutionError):
            await bundle.resolve_bundle(installer, install=True)
        assert invoke.await_args_list == [
            call("verify"), call("verify"), call("ensure", candidate=None, progress=None),
            call("verify"), call("verify"),
        ]


@pytest.mark.anyio
async def test_never_execute_from_path_or_current_directory(tmp_path: Path) -> None:
    installer = tmp_path / zyra.INSTALLER
    installer.touch(mode=0o700)
    installer.write_bytes(b"test installer")
    nested = tmp_path / "nested"
    nested.mkdir()
    empty = nested / zyra.INSTALLER
    empty.touch(mode=0o700)
    invalid = [Path(zyra.INSTALLER), nested, empty, nested / ".." / zyra.INSTALLER]
    if sys.platform == "win32":
        script = tmp_path / "zyra.cmd"
        script.write_bytes(b"test installer")
        invalid.append(script)
    else:
        symlink = tmp_path / "linked"
        symlink.symlink_to(installer)
        no_execute = tmp_path / "disabled"
        no_execute.touch(mode=0o600)
        no_execute.write_bytes(b"test installer")
        invalid.extend((symlink, no_execute))
    with patch.object(zyra.RuntimeSource, "invoke") as invoke:
        for path in invalid:
            assert not zyra.installer_available(path)
            with pytest.raises(JavaScriptExecutionError, match="ZYRA_BIN"):
                await bundle.resolve_bundle(path, install=True)
        invoke.assert_not_called()


def test_runtime_receipt_pins_manifest_platform_and_entrypoints(tmp_path: Path) -> None:
    receipt = _receipt(tmp_path)
    for key, value in [
        ("component", "kernel"), ("target", "other"), ("version", "2.0.0"),
        ("node", str(tmp_path / "node")), ("root", "relative"),
        ("entry", str(tmp_path / "worker.js")), ("manifestSha256", "a" * 64),
        ("manifestSha256", receipt["manifestSha256"][:16] + "0" * 48),
    ]:
        with pytest.raises(ValueError):
            bundle.JavaScriptBundle.from_receipt(json.dumps({**receipt, key: value}).encode())
    root = Path(receipt["root"])
    (root / bundle.WORKER).write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest"):
        bundle.JavaScriptBundle.from_receipt(json.dumps(receipt).encode())
    (root / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="protocol"):
        bundle.JavaScriptBundle.from_receipt(json.dumps(receipt).encode())
    with pytest.raises(ValueError, match="protocol"):
        bundle.JavaScriptBundle.from_receipt(json.dumps(_receipt(tmp_path, 2)).encode())


@pytest.mark.anyio
async def test_cancelled_install_reaps_zyra(tmp_path: Path) -> None:
    process = Mock(returncode=None, communicate=AsyncMock(side_effect=asyncio.CancelledError),
                   wait=AsyncMock())
    installer = tmp_path / zyra.INSTALLER
    installer.touch(mode=0o700)
    installer.write_bytes(b"test installer")
    with patch.object(asyncio, "create_subprocess_exec", return_value=process) as launch:
        with pytest.raises(asyncio.CancelledError):
            await bundle.resolve_bundle(installer, install=True)
    assert launch.await_args.args == (str(installer), "verify", "sky", "--client", "mind")
    assert launch.await_args.kwargs["cwd"] == tmp_path
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()
