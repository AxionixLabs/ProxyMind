import sys
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from agent.adapters.protocol.native_callbacks import HostCallbacks
from agent.adapters.protocol.native_config import (
    HOST_CALLBACK_TIMEOUT_SEC,
    NativeRuntime,
)
from agent.adapters.protocol.native_sessions import connect_thread
from agent.application.turns.context import (
    AgentContext,
    TurnContext,
)
from agent.domain.policies import PermissionSettings
from metadata import const
from protocol.eidos import client as native_api
from protocol.eidos.connection import Connection
from protocol.eidos.errors import EidosError


@pytest.mark.anyio
async def test_custom_service_credentials_only_use_private_thread_configuration(tmp_path):
    routes = {
        "services": {"images": "art", "search": "lookup", "image_model": "draw"},
        "model_providers": {
            "art": {"name": "art", "base_url": "https://image.invalid", "experimental_bearer_token": "art-key"},
            "lookup": {"name": "lookup", "base_url": "https://search.invalid", "experimental_bearer_token": "web-key"},
        },
        "web_search": "live",
    }
    local = NativeRuntime(Path(sys.executable), tmp_path, service_settings=lambda: routes)
    config = await local.configure(str(tmp_path), {}, None, operation="management")
    options = local.service_config(config)
    assert options["services.image_model"] == "draw"
    assert options["web_search"] == "live"
    for name, secret in (("images", "art-key"), ("search", "web-key")):
        alias = options[f"services.{name}"]
        assert secret not in str(options)
        assert secret not in str(config.env)
        assert config.thread_config[f"model_providers.{alias}.experimental_bearer_token"] == secret


def test_conversation_defaults_preserve_local_instructions(tmp_path):
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    defaults = runtime.conversation_instructions()
    assert const.APP_DESC in defaults
    assert "先说结论" in defaults
    path = tmp_path / "config.toml"
    path.write_text('developer_instructions = "  "', encoding="utf-8")
    assert runtime.conversation_instructions() == defaults
    path.write_text('developer_instructions = "保留术语原文。"', encoding="utf-8")
    assert runtime.conversation_instructions() == defaults + "\n保留术语原文。"


@pytest.mark.anyio
async def test_kernel_capabilities_follow_frontend_and_allow_callback_cleanup(tmp_path):
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    preferences = {
        "model_provider": "local", "model": "test",
        "model_providers": {"local": {"wire_api": "responses", "base_url": "http://127.0.0.1:1/v1"}},
    }
    for interactive in (True, False):
        config = await runtime.configure(str(tmp_path), preferences, None, user_input=interactive)
        assert config.tool_capabilities["userInput"] is interactive
        assert ("userInput" in config.required_capabilities) is interactive
        assert ("features.default_mode_request_user_input=true" in config.config_overrides) is interactive
        assert config.callback_timeout > HOST_CALLBACK_TIMEOUT_SEC > 0
    management = await runtime.configure(str(tmp_path), {}, None, operation="management", user_input=True)
    assert management.tool_capabilities is None
    assert "userInput" not in management.required_capabilities
    assert "features.default_mode_request_user_input=true" not in management.config_overrides


@pytest.mark.anyio
@pytest.mark.parametrize("mode", ["tui", "child", "background", "no_presenter", "shell", "review"])
async def test_standard_form_negotiation_is_limited_to_local_interactive_roots(tmp_path, mode):
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    permissions = PermissionSettings("danger-full-access", "never")
    agent = AgentContext.root("sid")
    if mode == "child":
        agent = agent.child("worker", "helper")
    ctx = TurnContext.create(
        agent=agent, cid="cid", sid="sid", source="mcp_server" if mode == "background" else "tui",
        cwd=str(tmp_path), pref_config={}, permissions=permissions,
    )
    prefs = {
        "model_provider": "local", "model": "test",
        "model_providers": {"local": {"wire_api": "responses", "base_url": "http://127.0.0.1:1/v1"}},
    }
    host = HostCallbacks(ctx, prefs, None if mode == "no_presenter" else AsyncMock())
    config = await runtime.configure(
        ctx.cwd, prefs, None, operation="shell" if mode == "shell" else "turn", user_input=mode != "shell",
    )
    start = {"sandbox": permissions.sandbox_mode, "approvalPolicy": permissions.approval_policy}
    handshake = {
        "homeDirectory": config.home, "userAgent": f"test/{config.expected_version}",
        "protocolVersion": const.KERNEL_PROTOCOL_VERSION,
        "minProtocolVersion": 1, "supportedCapabilities": config.required_capabilities,
        "enabledCapabilities": config.required_capabilities,
    }
    rpc = AsyncMock(side_effect=[handshake, EidosError("stop at thread/start")])
    with (
        patch.object(native_api.EidosClient, "start", new_callable=AsyncMock),
        patch.object(Connection, "request", rpc),
        patch.object(Connection, "send", new_callable=AsyncMock),
        pytest.raises(EidosError, match="stop at thread/start"),
    ):
        async with connect_thread(runtime, None, host, config, start, {}, Mock(), review=mode == "review"):
            pytest.fail("unexpected thread creation")
    init, create = rpc.await_args_list
    assert init.args[0] == "initialize" and create.args[0] == "thread/start"
    extensions = init.args[1]["capabilities"]["extensions"]
    assert ("openai/standard-form-input" in extensions) is (mode == "tui")
    assert create.args[1].get("threadSource") == ("user" if mode == "tui" else None)
    assert create.args[1]["sandbox"] == "danger-full-access" and create.args[1]["approvalPolicy"] == "never"


@pytest.mark.anyio
async def test_runtime_expects_installed_kernel_version(tmp_path, monkeypatch):
    monkeypatch.setattr(native_api, "KERNEL_VERSION", "1.2.3")
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    config = await runtime.configure(str(tmp_path), {}, None, operation="management")
    assert config.expected_version == "1.2.3"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sandbox backend")
@pytest.mark.anyio
async def test_windows_sandbox_defaults_only_when_unconfigured(tmp_path):
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    path = tmp_path / "config.toml"
    with native_api.ReceiptStore() as store:
        path.write_text("[windows]\nallow_mxc = false\n", encoding="utf-8")
        default = await runtime.configure(str(tmp_path), {}, store, operation="management")
        assert 'windows.sandbox="unelevated"' in default.config_overrides
        path.write_text('windows.sandbox = "elevated"\n', encoding="utf-8")
        explicit = await runtime.configure(str(tmp_path), {}, store, operation="management")
        assert not any(value.startswith("windows.sandbox=") for value in explicit.config_overrides)
