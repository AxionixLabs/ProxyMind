import sys
from pathlib import Path

import pytest

from agent.adapters.protocol.native_config import (
    HOST_CALLBACK_TIMEOUT_SEC,
    NativeRuntime,
)
from agent.ports.process_tools import EXEC_COMMAND_DEFAULT_TIMEOUT_SEC
from metadata import const


@pytest.mark.anyio
async def test_server_config_does_not_forward_process_options_or_service_credentials(tmp_path):
    pytest.importorskip("agent_runtime")
    routes = {
        "images": {"name": "art", "base_url": "https://image.invalid", "apikey": "art-key", "model": "draw"},
        "search": {"name": "lookup", "base_url": "https://search.invalid", "apikey": "web-key"},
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
        assert config.env[options[f"model_providers.{alias}.env_key"]] == secret
    remote = NativeRuntime(None, tmp_path, service_settings=lambda: routes, server_url="wss://host.invalid")
    config = await remote.configure(str(tmp_path), {}, None, user_input=True)
    assert config.server_url == remote.server_url
    assert not (config.home or config.cwd or config.env or config.server_bin or config.config_overrides)
    assert remote.service_config(config) == {}
    assert "userInput" in config.required_capabilities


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
    pytest.importorskip("agent_runtime")
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    preferences = {"primary": {"enabled": True, "model": "test", "base_url": "http://127.0.0.1:1/v1"}}
    for interactive in (True, False):
        config = await runtime.configure(str(tmp_path), preferences, None, user_input=interactive)
        assert config.tool_capabilities["userInput"] is interactive
        assert ("userInput" in config.required_capabilities) is interactive
        assert ("features.default_mode_request_user_input=true" in config.config_overrides) is interactive
        assert config.callback_timeout > HOST_CALLBACK_TIMEOUT_SEC >= EXEC_COMMAND_DEFAULT_TIMEOUT_SEC + 210
    management = await runtime.configure(str(tmp_path), {}, None, operation="management", user_input=True)
    assert management.tool_capabilities is None
    assert "userInput" not in management.required_capabilities
    assert "features.default_mode_request_user_input=true" not in management.config_overrides


@pytest.mark.anyio
async def test_runtime_expects_installed_sdk_version(tmp_path, monkeypatch):
    sdk = pytest.importorskip("agent_runtime")
    monkeypatch.setattr(sdk, "__version__", "1.2.3")
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    config = await runtime.configure(str(tmp_path), {}, None, operation="management")
    assert config.expected_version == "1.2.3"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows sandbox backend")
@pytest.mark.anyio
async def test_windows_sandbox_defaults_only_when_unconfigured(tmp_path):
    sdk = pytest.importorskip("agent_runtime")
    runtime = NativeRuntime(Path(sys.executable), tmp_path)
    path = tmp_path / "config.toml"
    with sdk.ReceiptStore() as store:
        path.write_text("[windows]\nallow_mxc = false\n", encoding="utf-8")
        default = await runtime.configure(str(tmp_path), {}, store, operation="management")
        assert 'windows.sandbox="unelevated"' in default.config_overrides
        path.write_text('windows.sandbox = "elevated"\n', encoding="utf-8")
        explicit = await runtime.configure(str(tmp_path), {}, store, operation="management")
        assert not any(value.startswith("windows.sandbox=") for value in explicit.config_overrides)
