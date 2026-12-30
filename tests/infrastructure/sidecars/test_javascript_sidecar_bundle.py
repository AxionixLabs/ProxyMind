import asyncio
import json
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
from infrastructure.update import (
    sky_manifest,
    zyra,
)
from tests.fixtures import public_identifiers as published
from tests.fixtures.sky import sky_receipt


def _parse_bundle(data: bytes) -> bundle.JavaScriptBundle:
    return bundle.JavaScriptBundle.from_verified(zyra.Receipt.parse(data, "sky", zyra.native_target()))


@pytest.mark.anyio
async def test_only_first_use_can_install_and_bad_receipts_do_not_trigger_install(tmp_path: Path) -> None:
    installer = tmp_path / zyra.INSTALLER
    installer.touch(mode=0o700)
    installer.write_bytes(b"test installer")
    receipt = sky_receipt(tmp_path)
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


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 安装器路径分隔符")
def test_mixed_install_root_separators_keep_fixed_entrypoints(tmp_path: Path) -> None:
    receipt = sky_receipt(tmp_path)
    for field in ("root", "node", "entry"):
        receipt[field] = receipt[field].replace("\\", "/", 1)
    assert _parse_bundle(json.dumps(receipt).encode()).node == Path(receipt["root"]) / bundle.NODE
    for field in ("node", "entry"):
        invalid = {**receipt, field: receipt[field].replace("/", "/other/../", 1)}
        with pytest.raises(ValueError, match="Invalid Sky runtime paths"):
            _parse_bundle(json.dumps(invalid).encode())


def test_runtime_receipt_pins_manifest_platform_and_entrypoints(tmp_path: Path) -> None:
    receipt = sky_receipt(tmp_path)
    for key, value in [
        ("component", "kernel"), ("target", "other"), ("version", "2.0.0"),
        ("node", str(tmp_path / "node")), ("root", "relative"),
        ("entry", str(tmp_path / "worker.js")), ("manifestSha256", "a" * 64),
        ("manifestSha256", receipt["manifestSha256"][:16] + "0" * 48),
    ]:
        with pytest.raises(ValueError):
            _parse_bundle(json.dumps({**receipt, key: value}).encode())
    root = Path(receipt["root"])
    (root / bundle.WORKER).write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest"):
        _parse_bundle(json.dumps(receipt).encode())
    (root / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="protocol"):
        _parse_bundle(json.dumps(receipt).encode())


@pytest.mark.parametrize("invalid", [
    {"protocol": True}, {"protocol": 2}, {"worker_protocol": True},
    {"worker_protocol": 2}, {"extra_worker_field": True},
])
def test_sky_rejects_incompatible_manifest_even_when_digest_matches(tmp_path, invalid):
    receipt = sky_receipt(tmp_path, **invalid)
    with pytest.raises(ValueError, match="protocol"):
        _parse_bundle(json.dumps(receipt).encode())


def test_sky_rejects_ambiguous_protocol_and_oversized_worker(tmp_path: Path) -> None:
    receipt = sky_receipt(tmp_path)
    root = Path(receipt["root"])
    size = (root / bundle.WORKER).stat().st_size
    with patch.object(sky_manifest, "MAX_WORKER_BYTES", size):
        assert sky_manifest.verify_sky_manifest(root, receipt["target"]).sha256 == receipt["manifestSha256"]
    with patch.object(sky_manifest, "MAX_WORKER_BYTES", size - 1), pytest.raises(ValueError, match="Oversized"):
        sky_manifest.verify_sky_manifest(root, receipt["target"])
    (root / "manifest.json").write_bytes(b'{"protocol":2,"protocol":1}')
    with pytest.raises(ValueError, match="Duplicate"):
        sky_manifest.verify_sky_manifest(root, receipt["target"])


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
    assert launch.await_args.args == (str(installer), "verify", "sky", "--client", published.COMMAND)
    assert launch.await_args.kwargs["cwd"] == tmp_path
    process.kill.assert_called_once_with()
    process.wait.assert_awaited_once_with()
