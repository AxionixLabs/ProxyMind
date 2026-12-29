# -*- coding: utf-8 -*-

import asyncio
import json
import os
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from infrastructure.update.zyra import (
    INSTALLER,
    Receipt,
    RuntimeSource,
    runtime_environment,
)
from tests.fixtures import public_identifiers as published


def test_runtime_child_does_not_inherit_release_credentials() -> None:
    environment = {
        "PUBLIC_RUNTIME_SIGNING_KEY": "private", "public_runtime_r2_access_key": "secret",
        "RUNTIME_R2_ACCOUNT_ID": "old", "SKY_R2_SECRET_ACCESS_KEY": "secret",
        "HELIX_MCP_AUTH_KEY": "auth", "ZYRA_PROGRESS": "1",
        "ZYRA_INSTALL_ROOT": "/safe/install", "SystemRoot": "os",
    }
    assert runtime_environment(environment) == {"ZYRA_INSTALL_ROOT": "/safe/install", "SystemRoot": "os"}


def _receipt(tmp_path: Path, digest: str) -> Receipt:
    root = tmp_path / "runtimes" / "cua_node" / digest[:16]
    root.mkdir(parents=True, exist_ok=True)
    return Receipt(
        component="sky", target="win32-x64", version="0.1.0", manifestSha256=digest,
        root=str(root), entry=str(root / "worker"),
    )


def _check(active: Receipt, latest: Receipt, **changes: str) -> bytes:
    return json.dumps({
        "component": active.component, "target": active.target,
        "currentManifestSha256": active.manifestSha256,
        "desiredManifestSha256": active.manifestSha256,
        "latestManifestSha256": latest.manifestSha256,
        "updateAvailable": active != latest, **changes,
    }).encode()


def test_receipt_rejects_duplicate_fields(tmp_path: Path) -> None:
    receipt = _receipt(tmp_path, "a" * 64)
    raw = receipt.model_dump_json().encode()
    assert Receipt.parse(raw, "sky", receipt.target) == receipt
    with pytest.raises(ValueError, match="Duplicate"):
        Receipt.parse(b'{"component":"other",' + raw[1:], "sky", receipt.target)


@pytest.mark.anyio
async def test_background_check_is_coalesced_and_activated_only_after_validation(tmp_path: Path) -> None:
    source = RuntimeSource(tmp_path / INSTALLER, "sky", "win32-x64", tmp_path / "meta")
    active = _receipt(tmp_path, "a" * 64)
    ready = _receipt(tmp_path, "b" * 64)
    actions = []

    async def invoke(action, **kwargs):
        actions.append(action)
        if action == "check":
            return _check(active, ready)
        if action == "activate":
            assert kwargs["candidate"] == ready.manifestSha256
        return ready.model_dump_json().encode()

    def validate(receipt):
        assert receipt == ready
        actions.append("validate")

    with patch.object(RuntimeSource, "invoke", side_effect=invoke):
        await asyncio.gather(*(source._refresh(active, validate) for _ in range(4)))
        await source._refresh(active, validate)
        assert actions == ["check", "prepare", "validate", "activate"]
        assert active.manifestSha256 == "a" * 64
        stamp = source.metadata / "last-check"
        os.utime(stamp, (0, 0))
        await source._refresh(active, validate)
        assert actions == ["check", "prepare", "validate", "activate"] * 2


@pytest.mark.anyio
@pytest.mark.parametrize("status", ["offline", "rejected", "rollback", "changed", "current", "wrong-component"])
async def test_rollback_or_missing_update_never_activates(tmp_path: Path, status: str) -> None:
    source = RuntimeSource(tmp_path / INSTALLER, "sky", "win32-x64", tmp_path / "meta")
    active = _receipt(tmp_path, "a" * 64)
    ready = _receipt(tmp_path, "b" * 64)
    result = {
        "offline": None,
        "rejected": b"{}",
        "rollback": _check(active, ready, desiredManifestSha256=ready.manifestSha256),
        "changed": _check(active, ready, currentManifestSha256="c" * 64),
        "current": _check(active, active),
        "wrong-component": _check(active, ready, component="cua"),
    }[status]
    validate = Mock()
    with patch.object(RuntimeSource, "invoke", return_value=result) as invoke:
        await source._refresh(active, validate)
        invoke.assert_awaited_once_with("check")
        validate.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("fault", ["moved", "bad-files", "expired"])
async def test_update_revalidates_discovered_digest_and_candidate(tmp_path: Path, fault: str) -> None:
    source = RuntimeSource(tmp_path / INSTALLER, "sky", "win32-x64", tmp_path / "meta")
    active = _receipt(tmp_path, "a" * 64)
    next_release = _receipt(tmp_path, "b" * 64)
    candidate = active if fault == "moved" else next_release
    prepared = candidate.model_dump_json().encode() if fault != "expired" else None
    validate = Mock(side_effect=ValueError("bad files"))
    with patch.object(RuntimeSource, "invoke", side_effect=[_check(active, next_release), prepared]) as invoke:
        await source._refresh(active, validate)
        assert [call.args[0] for call in invoke.await_args_list] == ["check", "prepare"]
        assert validate.call_count == (1 if fault == "bad-files" else 0)


@pytest.mark.anyio
async def test_install_progress_and_receipt_use_separate_channels(tmp_path: Path) -> None:
    installer = tmp_path / INSTALLER
    installer.write_bytes(b"fixture")
    installer.chmod(0o755)
    source = RuntimeSource(installer, "sky", "win32-x64", tmp_path / "meta")
    status = asyncio.StreamReader()
    status.feed_data(b"other diagnostic\nzyra-progress 0 0\nzyra-progress 100 99\nzyra-progress 50 100\n")
    status.feed_eof()
    progress = {}
    child = Mock(returncode=0, stderr=status, communicate=AsyncMock(return_value=(b"proof", b"")))
    with patch.object(asyncio, "create_subprocess_exec", return_value=child) as launch:
        assert await source.invoke("ensure", progress=progress) == b"proof"
    assert progress["stage"] == "downloading" and progress["phase"] == 0.5
    assert progress["done"] == 50 and progress["total"] == 100
    assert launch.await_args.args == (str(installer), "ensure", "sky", "--client", published.COMMAND)
    assert launch.await_args.kwargs["cwd"] == tmp_path
    assert launch.await_args.kwargs["env"]["ZYRA_PROGRESS"] == "1"
    assert "HELIX_MCP_AUTH_KEY" not in launch.await_args.kwargs["env"]


@pytest.mark.anyio
async def test_partial_progress_cancellation_reaps_installer(tmp_path: Path) -> None:
    installer = tmp_path / INSTALLER
    installer.write_bytes(b"fixture")
    installer.chmod(0o755)
    source = RuntimeSource(installer, "sky", "win32-x64", tmp_path / "meta")
    stream = asyncio.StreamReader()
    started = asyncio.Event()
    child = Mock(returncode=None, stderr=stream, wait=AsyncMock())

    async def launch(*args, **kwargs):
        started.set()
        return child

    with patch.object(asyncio, "create_subprocess_exec", side_effect=launch):
        task = asyncio.create_task(source.invoke("ensure", progress={}))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    child.kill.assert_called_once_with()
    child.wait.assert_awaited_once_with()
