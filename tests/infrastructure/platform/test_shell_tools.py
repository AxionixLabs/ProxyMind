# -*- coding: utf-8 -*-

import asyncio
import json
import stat
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from infrastructure.config.paths import ApplicationLayout
from infrastructure.platform import shell_tools
from infrastructure.update.zyra import (
    Receipt,
    RuntimeSource,
)


def _layout(root: Path, platform: str = "win32") -> ApplicationLayout:
    return ApplicationLayout("source", platform, root / "main.py", root)


def _receipt(root: Path, platform: str = "win32") -> bytes:
    directory = root / "bin" / ("a" * 16)
    directory.mkdir(parents=True)
    entry = directory / ("rg.exe" if platform == "win32" else "rg")
    entry.write_bytes(b"trusted binary")
    entry.chmod(0o755)
    return json.dumps({
        "component": "rg", "target": "win32-x64" if platform == "win32" else "darwin-arm64",
        "manifestSha256": "a" * 64, "version": "15.0.0", "entry": str(entry), "root": str(directory),
    }).encode()


@pytest.mark.anyio
@pytest.mark.parametrize("platform", ["win32", "darwin"])
async def test_search_tool_is_verified_and_installed_without_other_tools(tmp_path: Path, platform: str) -> None:
    data = _receipt(tmp_path, platform)
    with (
        patch.object(shell_tools, "installer_available", return_value=True),
        patch.object(shell_tools, "macos_path_has_quarantine", return_value=False),
        patch.object(RuntimeSource, "invoke", autospec=True, side_effect=[None, data, data]) as invoke,
        patch.object(RuntimeSource, "schedule") as updates,
        patch.object(shell_tools, "prepend_path") as route,
    ):
        await shell_tools.route_shell_tools(_layout(tmp_path, platform))
        route.assert_called_once_with(tmp_path / "bin" / ("a" * 16))
        updates.assert_not_called()
        await shell_tools.route_shell_tools(_layout(tmp_path, platform))
        updates.assert_called_once()
        assert [(call.args[0].component, call.args[1]) for call in invoke.await_args_list] == [
            ("rg", "verify"), ("rg", "ensure"), ("rg", "verify"),
        ]


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [
    "wrong-command", "wrong-platform", "outside", "extra", "quarantined", "invalid-mode", "short", "unavailable",
])
async def test_rejected_search_tool_preserves_path(tmp_path: Path, failure: str) -> None:
    data = json.loads(_receipt(tmp_path, "darwin"))
    if failure == "extra":
        (Path(data["root"]) / "other").write_bytes(b"shadow")
    elif failure == "wrong-platform":
        data["target"] = "win32-x64"
    elif failure == "outside":
        data["entry"] = str(tmp_path / "rg")
    elif failure == "short":
        data["manifestSha256"] = data["manifestSha256"][:16]
    elif failure == "wrong-command":
        data["component"] = "sky"
    with (
        patch.object(shell_tools, "installer_available", return_value=True),
        patch.object(shell_tools, "macos_path_has_quarantine", return_value=failure == "quarantined"),
        patch.object(shell_tools.os, "access", return_value=failure != "invalid-mode"),
        patch.object(RuntimeSource, "invoke", return_value=None if failure == "unavailable" else json.dumps(data).encode()),
        patch.object(RuntimeSource, "schedule") as updates,
        patch.object(shell_tools, "prepend_path") as route,
    ):
        await shell_tools.route_shell_tools(_layout(tmp_path, "darwin"))
        route.assert_not_called()
        updates.assert_not_called()


def test_search_tool_rejects_windows_directory_junction(tmp_path: Path) -> None:
    data = _receipt(tmp_path)
    receipt = Receipt.parse(data, "rg", "win32-x64")
    junction = SimpleNamespace(
        st_mode=stat.S_IFDIR,
        st_file_attributes=stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT,
    )
    with patch.object(Path, "lstat", autospec=True, return_value=junction):
        with pytest.raises(ValueError, match="runtime receipt"):
            Receipt.parse(data, "rg", "win32-x64")
        with pytest.raises(ValueError, match="ripgrep"):
            shell_tools._validate_rg(receipt)


@pytest.mark.parametrize("directory", [True, False])
def test_search_tool_rechecks_links_after_receipt(tmp_path: Path, directory: bool) -> None:
    receipt = Receipt.parse(_receipt(tmp_path), "rg", "win32-x64")
    path = Path(receipt.root if directory else receipt.entry)
    target = path.rename(tmp_path / "original")
    try:
        path.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege is unavailable")
        raise
    with pytest.raises(ValueError, match="ripgrep"):
        shell_tools._validate_rg(receipt)


@pytest.mark.anyio
async def test_source_without_installer_and_slow_remote_are_optional(tmp_path: Path) -> None:
    async def blocked(action, **kwargs):
        if action == "ensure":
            await asyncio.Event().wait()
        return None

    with (
        patch.object(shell_tools, "installer_available", side_effect=[False, True]),
        patch.object(shell_tools, "_PREPARE_TIMEOUT", 0.05),
        patch.object(RuntimeSource, "invoke", side_effect=blocked) as invoke,
        patch.object(shell_tools, "prepend_path") as route,
    ):
        await shell_tools.route_shell_tools(_layout(tmp_path))
        invoke.assert_not_awaited()
        await asyncio.wait_for(shell_tools.route_shell_tools(_layout(tmp_path)), 1)
        assert [call.args[0] for call in invoke.await_args_list] == ["verify", "ensure"]
        route.assert_not_called()
