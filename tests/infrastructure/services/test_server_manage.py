# -*- coding: utf-8 -*-

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from infrastructure.errors import AppError
from infrastructure.services import server_manager
from infrastructure.services.runtime_setup import resolve_service_runtime
from infrastructure.services.server_manager import ServerManage


@pytest.mark.anyio
async def test_spawn_uses_configured_working_directory(
    monkeypatch,
    tmp_path,
) -> None:
    calls = []

    async def create_subprocess(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(pid=1234)

    monkeypatch.setattr(
        server_manager.asyncio,
        "create_subprocess_exec",
        create_subprocess,
    )

    source = Path(server_manager.__file__).resolve().parents[2]
    spec = resolve_service_runtime(
        platform="darwin",
        cache_root=tmp_path / "runtimes",
        level="INFO",
        packaged=False,
        application_root=str(source),
    )
    server = ServerManage(spec, env={"HELIX_MCP_AUTH_KEY": "untrusted", "HELIX_HOME": str(tmp_path)})
    try:
        with patch.object(server_manager.config, "MASTER", "test-host-credential"):
            await server.spawn()
            await server.spawn()
    finally:
        await server.close()

    assert calls[0][0] == (sys.executable, "-m", "sidecars.helix.service", "--level", "INFO")
    assert calls[0][1]["cwd"] == str(source)
    assert len(calls) == 2
    for _, kwargs in calls:
        assert kwargs["env"]["HELIX_MCP_AUTH_KEY"] == "test-host-credential"
        assert kwargs["env"]["HELIX_HOME"] == str(tmp_path)
    assert server.env["HELIX_MCP_AUTH_KEY"] == "untrusted"


@pytest.mark.anyio
async def test_spawn_rejects_untrusted_source_root(tmp_path: Path) -> None:
    spec = resolve_service_runtime(
        platform="darwin",
        cache_root=tmp_path / "runtimes",
        level="INFO",
        packaged=False,
        application_root=str(tmp_path),
    )
    server = ServerManage(spec)
    try:
        with patch.object(server_manager.asyncio, "create_subprocess_exec") as spawn:
            with pytest.raises(AppError, match="trusted"):
                await server.spawn()
            spawn.assert_not_called()
    finally:
        await server.close()
