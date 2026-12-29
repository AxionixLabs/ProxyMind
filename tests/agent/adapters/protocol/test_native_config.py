import sys
from pathlib import Path

import pytest

from agent.adapters.protocol.native_config import NativeRuntime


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
