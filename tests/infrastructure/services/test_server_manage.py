# -*- coding: utf-8 -*-

import sys
from types import SimpleNamespace

import pytest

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

    spec = resolve_service_runtime(
        platform="darwin",
        cache_root=tmp_path / "runtimes",
        level="INFO",
        packaged=False,
        application_root=str(tmp_path),
    )
    server = ServerManage(spec.launch_command, cwd=spec.working_directory)
    try:
        await server.spawn()
    finally:
        await server.close()

    assert calls[0][0] == (sys.executable, "-m", "sidecars.helix.service", "--level", "INFO")
    assert calls[0][1]["cwd"] == str(tmp_path)
