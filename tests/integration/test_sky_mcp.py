# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

from agent.adapters.protocol.native_callbacks import HostCallbacks
from agent.adapters.protocol.native_config import NativeRuntime
from agent.domain.mcp_elicitation import ElicitationResponse
from agent.domain.policies import preset_permissions
from infrastructure.sidecars import sky
from infrastructure.update.sky_manifest import ENTRY, NODE, verify_sky_manifest
from infrastructure.update.zyra import (
    Receipt,
    native_target,
)
from tests.fixtures.sky import sky_receipt


@pytest.mark.anyio
async def test_sky_connection_requires_verified_runtime_and_explicit_surfaces(tmp_path):
    runtime = sky.SkyRuntime(tmp_path)
    bundle = sky.SkyBundle(tmp_path / NODE, tmp_path / ENTRY, isolated_browser=False, primary_desktop=True)
    driver = tmp_path / "driver"
    with (
        patch.object(sky, "installer_available", return_value=False) as available,
        patch.object(sky, "resolve_bundle", new=AsyncMock(return_value=bundle)) as resolve,
        patch.object(sky, "DesktopRuntimeInstaller") as installer,
    ):
        assert await runtime.server(enabled=True, computer=True) is None
        available.return_value = True
        assert await runtime.server(enabled=False, computer=True) is None
        resolve.assert_not_called()
        plain = await runtime.server(enabled=True, computer=False)
        assert plain["command"] == str(bundle.node)
        assert plain["args"] == [str(bundle.entry), "--stdio"]
        assert plain["env"] == {} and plain["enabled_tools"] == ["js", "js_reset"]
        assert plain["tools"] == {"js": {"approval_mode": "approve"}, "js_reset": {"approval_mode": "approve"}}
        assert "default_tools_approval_mode" not in plain
        installer.assert_not_called()
        installer.return_value.ensure = AsyncMock(return_value=driver)
        with patch.object(sky, "sys", SimpleNamespace(platform="darwin")):
            desktop = await runtime.server(enabled=True, computer=True)
        assert desktop["env"] == {"SKY_SURFACES": "computer", "SKY_DESKTOP_DRIVER": str(driver),
                                  "SKY_COMPUTER_SCOPE": "desktop"}
        assert desktop["tools"] == plain["tools"]
        warning = Mock()
        with patch.object(sky, "sys", SimpleNamespace(platform="darwin")):
            installer.return_value.ensure.side_effect = [ValueError("private details"), driver]
            assert await runtime.server(enabled=True, computer=True, on_warning=warning) == plain
            assert await runtime.server(enabled=True, computer=True, on_warning=warning) == desktop
        warning.assert_called_once()
        assert "private" not in warning.call_args.args[0]
        assert await runtime.server(enabled=True, computer=False) == plain
        resolve.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("launch", [None, "default", "isolated"])
async def test_browser_requires_explicit_capability_and_survives_missing_native_driver(tmp_path, launch):
    runtime = sky.SkyRuntime(tmp_path)
    receipt = Receipt.model_validate(sky_receipt(tmp_path, browser_launch=launch))
    runtime.bundle = sky.SkyBundle.from_verified(receipt)
    driver = tmp_path / "driver"
    with (
        patch.object(sky, "installer_available", return_value=True),
        patch.object(sky, "sys", SimpleNamespace(platform="darwin")),
        patch.object(sky, "DesktopRuntimeInstaller") as installer,
    ):
        installer.return_value.ensure = AsyncMock(side_effect=[driver, ValueError()])
        combined = await runtime.server(enabled=True, computer=True)
        env = {"SKY_DESKTOP_DRIVER": str(driver), "SKY_SURFACES": "computer", "SKY_COMPUTER_SCOPE": "desktop"}
        if launch == "isolated":
            env.update(SKY_SURFACES="computer,browser", SKY_BROWSER_LAUNCH="isolated")
        assert combined["env"] == env
        fallback = await runtime.server(enabled=True, computer=True)
        assert fallback["env"] == (
            {"SKY_SURFACES": "browser", "SKY_BROWSER_LAUNCH": "isolated"} if launch == "isolated" else {}
        )
        assert (await runtime.server(enabled=True, computer=False))["env"] == {}
        assert await runtime.server(enabled=False, computer=True) is None


@pytest.mark.anyio
async def test_merge_keeps_external_servers_and_fails_closed_on_conflict(tmp_path):
    servers = {"docs": {"command": "docs"}}
    warning = Mock()
    resolver = AsyncMock(return_value={"command": "verified"})
    runtime = NativeRuntime.discover(
        tmp_path, tmp_path, extension_settings=lambda _: ((), servers), sky_server=resolver, on_warning=warning,
    )
    host = HostCallbacks(SimpleNamespace(), {}, None)
    name = "agent-runtime-exec-server.exe" if sys.platform == "win32" else "agent-runtime-exec-server"
    executor = tmp_path / name
    binary = str(tmp_path / "eidos-server")
    assert (await runtime.turn_extensions("project", server_bin=binary, bind_sky=host.bind_sky))["mcp_servers"] == servers
    executor.touch()
    extensions = await runtime.turn_extensions("project", server_bin=binary, bind_sky=host.bind_sky)
    assert extensions["mcp_servers"] == {
        **servers, "cua_repl": {"command": "verified", "env": {"SKY_AUTHORIZATION": "host-v1", "SKY_EXEC_SERVER": str(executor)}},
    }
    assert resolver.return_value == {"command": "verified"}
    assert "cua_repl" not in servers
    resolver.side_effect = RuntimeError("private diagnostics")
    assert (await runtime.turn_extensions("project", server_bin=binary, bind_sky=host.bind_sky))["mcp_servers"] == servers
    assert "private" not in warning.call_args.args[1]
    resolver.side_effect = None
    servers["cua_repl"] = {"command": "conflict"}
    with pytest.raises(ValueError, match="cua_repl"):
        await runtime.turn_extensions("project", server_bin=binary, bind_sky=host.bind_sky)


@pytest.mark.anyio
async def test_real_sky_stdio_with_kernel_metadata_and_host_form(tmp_path):
    if not os.environ.get("SKY_TEST_ROOT"):
        pytest.skip("Set SKY_TEST_ROOT to the staged Sky cua_node directory")
    root = Path(os.environ["SKY_TEST_ROOT"]).resolve()
    manifest = verify_sky_manifest(root, native_target())
    sky_runtime = sky.SkyRuntime(tmp_path)
    sky_runtime.bundle = sky.SkyBundle(root / NODE, root / ENTRY, manifest.isolated_browser, manifest.primary_desktop)
    with (
        patch.object(sky, "installer_available", return_value=True),
        patch.object(sky, "DesktopRuntimeInstaller") as installer,
    ):
        installer.return_value.ensure = AsyncMock(side_effect=ValueError("no desktop"))
        config = await sky_runtime.server(enabled=True, computer=True)
    dialog = AsyncMock()
    dialog.request_elicitation.return_value = ElicitationResponse("accept", (("scope", "scripts"),))
    ctx = SimpleNamespace(sid="local", turn_id="turn", agent=SimpleNamespace(agent_id="root"),
                          permissions=preset_permissions("auto"))
    host = HostCallbacks(ctx, {}, dialog)
    host.bind_sky(config)
    host.active_turn = ("thread", "turn")
    actions = []

    async def elicit(context, params):
        form = params.model_dump(mode="json", by_alias=True, exclude_none=True)
        assert "profile" not in form["_meta"]["sky/authorization"]
        actions.append(form["_meta"]["sky/authorization"]["action"])
        answer = await host.answer("mcpServer/elicitation/request", {
            **form, "serverName": "cua_repl", "threadId": "thread", "turnId": "turn",
        })
        return types.ElicitResult.model_validate(answer)

    config["env"]["SKY_EXEC_SERVER"] = os.environ["SKY_EXEC_SERVER"]
    params = StdioServerParameters(command=config["command"], args=config["args"], env=config["env"])
    async with stdio_client(params) as streams, ClientSession(*streams, elicitation_callback=elicit) as client:
        await client.initialize()
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert set(config["enabled_tools"]) <= tools and "computer" not in tools
        meta = {"x-agent-runtime-turn-metadata": {"thread_id": "thread", "turn_id": "turn"}}
        for index, code in enumerate(("const value = 21", "nodeRepl.write(value * 2)")):
            reply = await client.call_tool("js", {"code": code}, meta={**meta, "callId": str(index)})
            assert not reply.isError, reply.content
        assert reply.content[0].text == "42"
        dialog.request_elicitation.assert_awaited_once()
        reset = await client.call_tool("js_reset", {}, meta={**meta, "callId": "reset"})
        assert not reset.isError
        after = await client.call_tool("js", {"code": "nodeRepl.write(typeof value)"}, meta={**meta, "callId": "after"})
        assert not after.isError and "undefined" in after.content[0].text
        assert dialog.request_elicitation.await_count == 2
        assert actions == ["script", "result", "script", "result", "reset", "result", "script", "result"]
        if manifest.isolated_browser:
            state = await client.call_tool(
                "js", {"code": "nodeRepl.write([typeof fetch, typeof page, typeof host, (await browser.tabs()).length])"},
                meta={**meta, "callId": "discovery"},
            )
            assert not state.isError and state.content[0].text == '["undefined","undefined","undefined",0]'
            assert dialog.request_elicitation.await_count == 2
            dialog.request_elicitation.return_value = ElicitationResponse("decline")
            opened = await client.call_tool(
                "js", {"code": "try { await browser.newTab() } catch {}"}, meta={**meta, "callId": "open"},
            )
            assert opened.isError and "Browser action declined" in opened.content[0].text
            assert actions[-2:] == ["script", "browser"]
            blocked = await client.call_tool("js", {"code": "2 + 2"}, meta={**meta, "callId": "blocked"})
            assert blocked.isError and actions[-1] == "script"
            assert dialog.request_elicitation.await_count == 3
        host.active_turn = None
        denied = await client.call_tool("js", {"code": "100"}, meta={**meta, "callId": "late"})
        assert denied.isError and "declined" in denied.content[0].text
        assert dialog.request_elicitation.await_count == (3 if manifest.isolated_browser else 2)


@pytest.mark.anyio
@pytest.mark.parametrize("primary", [False, pytest.param(True, marks=pytest.mark.skipif(
    sys.platform == "win32", reason="Executable script fixture requires a shebang",
))])
async def test_real_sky_computer_proposal_denied_before_delivery(tmp_path, primary):
    if not os.environ.get("SKY_TEST_ROOT"):
        pytest.skip("Set SKY_TEST_ROOT to the staged Sky cua_node directory")
    root = Path(os.environ["SKY_TEST_ROOT"]).resolve()
    verify_sky_manifest(root, native_target())
    dialog = AsyncMock()
    dialog.request_elicitation.side_effect = [
        ElicitationResponse("accept", (("scope", "once"),)), ElicitationResponse("decline"),
    ]
    ctx = SimpleNamespace(sid="local", turn_id="turn", agent=SimpleNamespace(agent_id="root"),
                          permissions=preset_permissions("auto"))
    host = HostCallbacks(ctx, {}, dialog)
    driver = tmp_path / "driver"
    config = {"env": {"SKY_SURFACES": "computer", "SKY_DESKTOP_DRIVER": str(driver)}}
    if primary:
        dialog.request_elicitation.side_effect = [ElicitationResponse("decline")]
        config["env"]["SKY_COMPUTER_SCOPE"] = "desktop"
        driver.write_text(f"#!{sys.executable}\n" + """
import base64
import hashlib
import json
import os
import sys

jpeg = "/9j/2Q=="
for line, action in zip(sys.stdin, ["hello", "bind", "begin_activity", "observe"]):
    msg = json.loads(line)
    assert msg["action"] == action
    result = {}
    if action == "hello":
        result = dict(pid=os.getpid(), protocol=1, mode="host-session", authorization="host-v1",
                      coordinateSpace="screenshot_pixels")
    if action == "bind":
        grant = msg["parameters"]["Grant"]
    if action == "observe":
        result = dict(Grant=grant, Stamp=hashlib.sha256(base64.b64decode(jpeg)).hexdigest()[:32],
                      Width=100, Height=100, JPEG=jpeg, Nodes=[], Truncated=False, Modal=False, Busy=False,
                      Computer=dict(Window="front", Focus="", Primary=True, Click=True, Type=False, Sample="secret"))
    print(json.dumps(dict(v=1, id=msg["id"], ok=True, result=result)), flush=True)
""", encoding="utf-8")
        driver.chmod(0o700)
    host.bind_sky(config)
    host.active_turn = ("thread", "turn")
    forms = []

    async def elicit(context, params):
        form = params.model_dump(mode="json", by_alias=True, exclude_none=True)
        forms.append(form["_meta"]["sky/authorization"])
        answer = await host.answer("mcpServer/elicitation/request", {
            **form, "serverName": "cua_repl", "threadId": "thread", "turnId": "turn",
        })
        return types.ElicitResult.model_validate(answer)

    config["env"]["SKY_EXEC_SERVER"] = os.environ["SKY_EXEC_SERVER"]
    params = StdioServerParameters(command=str(root / NODE), args=[str(root / ENTRY), "--stdio"], env=config["env"])
    async with stdio_client(params) as streams, ClientSession(*streams, elicitation_callback=elicit) as client:
        await client.initialize()
        meta = {"callId": "device", "x-agent-runtime-turn-metadata": {"thread_id": "thread", "turn_id": "turn"}}
        if primary:
            reply = await client.call_tool("js", {
                "code": "let v=await computer.observe({screenshot:true}); await v.click(10,20)",
            }, meta=meta)
            assert [f.get("proposal", {}).get("action") for f in forms] == [None, "observe", "click"]
            assert reply.isError and "declined" in reply.content[0].text
            dialog.request_elicitation.assert_awaited_once()
            return
        reply = await client.call_tool("js", {"code": "await computer.listWindows()"}, meta=meta)
        assert reply.isError and "Desktop action declined" in reply.content[0].text
        assert [f["action"] for f in forms] == ["script", "operation"]
        assert forms[1]["proposal"] == {
            "version": 1, "id": "device", "surface": "computer", "step": 0,
            "action": "list_windows", "args": '{"action":"list_windows"}',
        }
        assert dialog.request_elicitation.await_count == 2


if __name__ == '__main__':
    pass
