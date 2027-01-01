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

from infrastructure.sidecars import sky as bundle
from infrastructure.update import (
    sky_manifest,
    zyra,
)
from tests.fixtures import public_identifiers as published
from tests.fixtures.sky import sky_receipt


def _parse_bundle(data: bytes) -> bundle.SkyBundle:
    return bundle.SkyBundle.from_verified(zyra.Receipt.parse(data, "sky", zyra.native_target()))


@pytest.mark.parametrize("field", [
    "worker", "protocol", "sandbox", "tools", "driver", "atomic", "malformed", "computer", "browser", "turn",
])
def test_reject_mismatched_sky_contract(tmp_path: Path, field: str) -> None:
    root = Path(sky_receipt(tmp_path)["root"])
    path = root / "manifest.json"
    manifest = json.loads(path.read_bytes())
    contract = manifest["sky_mcp"]
    execution = contract["execution"]
    if field == "worker":
        execution["worker"] = manifest["node_repl"]["worker"]
    elif field == "protocol":
        contract["protocol"] = True
    elif field == "computer":
        contract["computer"] = "normalized"
    elif field == "browser":
        contract["browser"] = "page"
    elif field == "turn":
        contract["turn"] = "cell"
    elif field in ("sandbox", "atomic"):
        execution[field] = True
    elif field == "tools":
        contract["tools"].append("computer")
    elif field == "malformed":
        manifest["sky_mcp"] = {}
    else:
        execution["driver"] = True
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="host-v1") as failure:
        sky_manifest.verify_sky_manifest(root, zyra.native_target())
    assert not isinstance(failure.value, sky_manifest.MissingSkyMcp)


@pytest.mark.parametrize("profiles", [False, True])
def test_missing_execution_contract_requires_a_known_manifest(tmp_path: Path, profiles: bool) -> None:
    root = Path(sky_receipt(tmp_path)["root"])
    path = root / "manifest.json"
    manifest = json.loads(path.read_bytes())
    mcp = manifest["sky_mcp"]
    del mcp["execution"]
    if profiles:
        mcp["profiles"] = {"standalone": {}, "scoped": {}}
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(sky_manifest.MissingSkyMcp):
        sky_manifest.verify_sky_manifest(root, zyra.native_target())
    mcp["authorization"] = "unknown"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError) as failure:
        sky_manifest.verify_sky_manifest(root, zyra.native_target())
    assert not isinstance(failure.value, sky_manifest.MissingSkyMcp)


def test_older_runtime_needs_turn_budget_upgrade(tmp_path: Path) -> None:
    root = Path(sky_receipt(tmp_path)["root"])
    path = root / "manifest.json"
    manifest = json.loads(path.read_bytes())
    del manifest["sky_mcp"]["turn"]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(sky_manifest.MissingSkyMcp, match="turn"):
        sky_manifest.verify_sky_manifest(root, zyra.native_target())


@pytest.mark.parametrize("declared", [False, True])
def test_older_runtime_needs_browser_contract_upgrade(tmp_path: Path, declared: bool) -> None:
    root = Path(sky_receipt(tmp_path)["root"])
    path = root / "manifest.json"
    manifest = json.loads(path.read_bytes())
    if declared:
        manifest["sky_mcp"]["browser"] = "tabs-v1"
    else:
        del manifest["sky_mcp"]["browser"]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(sky_manifest.MissingSkyMcp, match="browser"):
        sky_manifest.verify_sky_manifest(root, zyra.native_target())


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
        with pytest.raises(RuntimeError):
            await bundle.resolve_bundle(installer, install=False)
        result = await bundle.resolve_bundle(installer, install=True)
        assert result.node == Path(receipt["node"])
        assert result.entry == Path(receipt["root"]) / bundle.ENTRY
        schedule.assert_not_called()
        assert await bundle.resolve_bundle(installer, install=True) == result
        schedule.assert_called_once()
        with pytest.raises(RuntimeError):
            await bundle.resolve_bundle(installer, install=True)
        assert invoke.await_args_list == [
            call("verify"), call("verify"), call("ensure", candidate=None, progress=None),
            call("verify"), call("verify"),
        ]


@pytest.mark.anyio
@pytest.mark.parametrize("installed", [True, False])
@pytest.mark.parametrize("compatible", [True, False])
@pytest.mark.parametrize("legacy", [{"mcp_enabled": False}, {"authorization": None}, {"atomic": False}])
async def test_legacy_sky_requires_verified_execution_candidate(tmp_path, installed, compatible, legacy):
    installer = tmp_path / zyra.INSTALLER
    installer.touch(mode=0o700)
    installer.write_bytes(b"test installer")
    previous = json.dumps(sky_receipt(tmp_path, **legacy)).encode()
    candidate = sky_receipt(tmp_path, **({} if compatible else legacy))
    payload = json.dumps(candidate).encode()
    replies = [previous] if installed else [None, previous]
    replies.append(payload)
    if compatible:
        replies.append(payload)
    with patch.object(zyra.RuntimeSource, "invoke", side_effect=replies) as invoke:
        if compatible:
            result = await bundle.resolve_bundle(installer, install=True)
            assert result.entry == Path(candidate["entry"])
            assert invoke.await_args == call("activate", candidate=candidate["manifestSha256"], progress=None)
        else:
            with pytest.raises(RuntimeError) as failure:
                await bundle.resolve_bundle(installer, install=True)
            assert isinstance(failure.value.__cause__, sky_manifest.MissingSkyMcp)
            assert invoke.await_args == call("prepare", candidate=None, progress=None)


@pytest.mark.anyio
@pytest.mark.parametrize("fault", ["probe", "receipt", "integrity", "unknown"])
async def test_only_known_verified_legacy_packages_can_trigger_upgrade(tmp_path, fault):
    installer = tmp_path / zyra.INSTALLER
    installer.touch(mode=0o700)
    installer.write_bytes(b"test installer")
    receipt = sky_receipt(tmp_path, authorization="host-v2" if fault == "unknown" else None)
    if fault == "receipt":
        receipt["manifestSha256"] = receipt["manifestSha256"][:16] + "0" * 48
    if fault == "integrity":
        Path(receipt["entry"]).write_bytes(b"changed")
    with patch.object(zyra.RuntimeSource, "invoke", return_value=json.dumps(receipt).encode()) as invoke:
        with pytest.raises(RuntimeError):
            await bundle.resolve_bundle(installer, install=fault != "probe")
        invoke.assert_awaited_once_with("verify")


@pytest.mark.anyio
async def test_legacy_package_cannot_be_selected_after_candidate_validation(tmp_path):
    installer = tmp_path / zyra.INSTALLER
    installer.touch(mode=0o700)
    installer.write_bytes(b"test installer")
    previous = json.dumps(sky_receipt(tmp_path, authorization=None)).encode()
    candidate = sky_receipt(tmp_path)
    with patch.object(zyra.RuntimeSource, "invoke", side_effect=[previous, json.dumps(candidate).encode(), previous]) as invoke:
        with pytest.raises(RuntimeError) as failure:
            await bundle.resolve_bundle(installer, install=True)
        assert "differs from candidate" in str(failure.value.__cause__)
        assert invoke.await_args == call("activate", candidate=candidate["manifestSha256"], progress=None)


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
            with pytest.raises(RuntimeError, match="ZYRA_BIN"):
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


@pytest.mark.parametrize("member", [sky_manifest.ENTRY, sky_manifest.WORKER])
def test_runtime_receipt_pins_manifest_platform_and_entrypoints(tmp_path: Path, member: str) -> None:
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
    (root / member).write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest"):
        _parse_bundle(json.dumps(receipt).encode())
    (root / "manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="protocol"):
        _parse_bundle(json.dumps(receipt).encode())


@pytest.mark.parametrize("invalid", [
    {"protocol": True}, {"protocol": 2}, {"worker_protocol": True},
    {"worker_protocol": 2}, {"extra_worker_field": True}, {"authorization": "host-v2"}, {"authorization": True},
])
def test_sky_rejects_incompatible_manifest_even_when_digest_matches(tmp_path, invalid):
    receipt = sky_receipt(tmp_path, **invalid)
    with pytest.raises(ValueError, match="protocol"):
        _parse_bundle(json.dumps(receipt).encode())


def test_sky_rejects_ambiguous_protocol_and_oversized_worker(tmp_path: Path) -> None:
    receipt = sky_receipt(tmp_path)
    root = Path(receipt["root"])
    size = (root / sky_manifest.WORKER).stat().st_size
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
