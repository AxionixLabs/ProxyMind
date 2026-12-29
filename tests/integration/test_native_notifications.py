# -*- coding: utf-8 -*-

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest

from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_sessions import NativeConnection
from composition import ApplicationHost
from frontends.tui.core.input import TuiInputModel
from frontends.tui.core.runtime import TuiRuntime


@pytest.mark.anyio
async def test_kernel_delivers_warning_and_live_skill_change(tmp_path: Path, repository_root: Path) -> None:
    pytest.importorskip("agent_runtime")
    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if not binary or not binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    home = tmp_path / "kernel"
    root = tmp_path / "workspace"
    (home / "rules").mkdir(parents=True)
    (home / "rules" / "broken.rules").write_text("prefix_rule(", encoding="utf-8")
    (root / ".git").mkdir(parents=True)
    for name in ("sample", "disabled"):
        folder = root / ".agents" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Original\n---\nExample.", encoding="utf-8",
        )
    warnings = asyncio.Queue()
    catalogs = asyncio.Queue()
    runtime = NativeRuntime(
        binary, home, skill_settings=lambda: {"disabled": ["disabled"]},
        on_warning=lambda cwd, value: warnings.put_nowait((cwd, value)),
        on_skills=lambda cwd, skills: catalogs.put_nowait((cwd, skills)),
    )
    config = await runtime.configure(str(root), {"primary": {
        "enabled": True, "model": "mock", "base_url": "http://127.0.0.1:1/v1", "route": "chat_completions",
    }}, None)
    connection = NativeConnection(config, {})
    try:
        await connection.open(home)
        thread = await connection.client.thread_start({
            "cwd": str(root), "sandbox": "read-only", "approvalPolicy": "never",
        })
        connection.tid = thread.thread.id
        connection.notifications = asyncio.create_task(connection.observe(runtime, thread.thread.id))
        async with asyncio.timeout(10):
            while True:
                cwd, warning = await warnings.get()
                if "custom rules not applied" in warning:
                    assert cwd == str(root)
                    assert "prefix_rule" not in warning
                    break
            (root / ".agents" / "skills" / "sample" / "SKILL.md").write_text(
                "---\nname: sample\ndescription: Edited\n---\nUpdated.", encoding="utf-8",
            )
            while True:
                cwd, skills = await catalogs.get()
                if any(skill.description == "Edited" for skill in skills):
                    break
        assert cwd == str(root)
        assert all(skill.name != "disabled" for skill in skills)
        ui = TuiRuntime(TuiInputModel(workspace_root=root))
        ui.refresh_skills(cwd, skills)
        assert ui.input_model.skills == skills
        ui.refresh_skills(str(tmp_path / "old"), ())
        assert ui.input_model.skills == skills
    finally:
        await connection.close()


@pytest.mark.anyio
async def test_warning_is_scoped_redacted_and_not_repeated(tmp_path: Path) -> None:
    api = pytest.importorskip("agent_runtime.generated.v2_all")
    app = Mock()
    host = SimpleNamespace(history_workspace=str(tmp_path), frontend=SimpleNamespace(application=app))
    runtime = NativeRuntime(
        None, tmp_path, on_warning=lambda cwd, text: ApplicationHost._kernel_warning(host, cwd, text),
    )
    warning = api.ConfigWarningNotification(summary="check api_key=secret-123", details="private")
    events = asyncio.Queue()
    for item in (
        warning, warning,
        api.WarningNotification(thread_id="other", message="wrong thread"),
        api.WarningNotification(thread_id="active", message=(
            "Under-development features enabled: default_mode_request_user_input. Host default."
        )),
        api.WarningNotification(thread_id="active", message=(
            "Under-development features enabled: default_mode_request_user_input, custom. Check settings."
        )),
        api.GuardianWarningNotification(thread_id="active", message="policy warning"),
    ):
        events.put_nowait(SimpleNamespace(payload=item))
    config = SimpleNamespace(cwd=str(tmp_path), config_overrides=("features.default_mode_request_user_input=true",))
    connection = NativeConnection(config, {}, tid="active")
    connection.client = SimpleNamespace(next_notification=events.get)
    connection.notifications = asyncio.create_task(connection.observe(runtime, "active"))
    try:
        async with asyncio.timeout(2):
            while not events.empty():
                await asyncio.sleep(0)
        views = [call.args[0] for call in app.emit.call_args_list]
        assert [view.payload["warnings"] for view in views] == [
            ("check api_key=<redacted>",),
            ("Under-development features enabled: default_mode_request_user_input, custom. Check settings.",),
            ("policy warning",),
        ]
        assert all(view.payload["stream"] == "stderr" and view.type == "config.warning" for view in views)
        assert "private" not in repr(views) and "secret-123" not in repr(views)
    finally:
        await connection.close()


@pytest.mark.anyio
@pytest.mark.parametrize("retired", ["close", "revision", "thread", "owner", "current"])
async def test_mcp_inventory_does_not_block_or_publish_on_old_connection(tmp_path: Path, retired: str) -> None:
    pytest.importorskip("agent_runtime")
    menu = Mock(connection_revision="initial")
    owner = Mock(return_value=menu)
    runtime = NativeRuntime(None, tmp_path, mcp_menu=owner)
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocked(*args, **kwargs):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            # 模拟连接回收与已完成的底层 RPC 同时返回。
            pass
        return SimpleNamespace(data=[], next_cursor=None)

    connection = NativeConnection(Mock(), {"mcpRevision": "initial"}, tid="tid")
    connection.client = Mock(request=AsyncMock(side_effect=blocked))
    connection.refresh_servers(runtime, "tid")
    await asyncio.wait_for(started.wait(), 2)
    pending = connection.inventory
    assert pending is not None and not pending.done()
    if retired == "close":
        await asyncio.wait_for(connection.close(), 1)
    elif retired == "revision":
        menu.connection_revision = "changed"
    elif retired == "thread":
        connection.tid = "changed"
    elif retired == "owner":
        owner.return_value = Mock(connection_revision="initial")
    release.set()
    await pending
    if retired == "current":
        menu.observe.assert_called_once_with({})
    else:
        menu.observe.assert_not_called()
    await connection.close()
