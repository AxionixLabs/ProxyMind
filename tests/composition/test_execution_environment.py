# -*- coding: utf-8 -*-

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest

import composition
from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_sessions import NativeSessions
from agent.domain.policies import preset_permissions
from agent.harness.sessions.environment import EnvironmentSession
from agent.harness.sessions.root import RootConversationSession
from agent.ports.environment import (
    EnvironmentChoice,
    EnvironmentSwitchError,
    SignInRequired,
)
from infrastructure.config.execution_environment import EnvironmentSettings
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore
from infrastructure.services.configuration_host.storage import save_service_config
from protocol.transport import config


ORIGIN = "https://agent.example"


@pytest.fixture
def host(monkeypatch, tmp_path):
    stores = composition._session_stores
    monkeypatch.setattr(composition, "_session_stores", lambda path: stores(path or tmp_path / "local"))
    monkeypatch.setattr(NativeRuntime, "probe", AsyncMock())
    history, transcripts, deletion = composition._session_stores(None)
    app = composition.ApplicationHost.__new__(composition.ApplicationHost)
    app._local_runtime = NativeRuntime(None, tmp_path / "kernel")
    app.config = ConfigSession(ConfigStore(tmp_path / "config.toml"), workspace=tmp_path)
    save_service_config(app.config, {"domain": "https://AGENT.example/"})
    app._environment_settings = EnvironmentSettings(tmp_path, app.config)
    app._environment_settings._auth = SimpleNamespace(
        token=AsyncMock(return_value="access-secret"), login=AsyncMock(), logout=AsyncMock(),
    )
    app.execution = SimpleNamespace(external_mcp=SimpleNamespace(reset=Mock()))
    app.local_sessions = NativeSessions(
        app._local_runtime, history, lambda: str(tmp_path), transcripts.writer, transcripts.path_for_session,
    )
    app.conversation = RootConversationSession(
        history,
        workspace=app.local_sessions.workspace,
        permissions=lambda: preset_permissions("auto"),
        preference_config=dict,
        fresh_preferences=AsyncMock(return_value={}),
        output_record_path="",
        transcript_factory=transcripts.writer,
        transcript_path_for=transcripts.path_for_session,
        event_session_close=app.local_sessions.close_session,
        await_cleanup=asyncio.shield,
        session_deletion_store=deletion,
        thread_deletion=app.local_sessions,
    )
    app.environment = EnvironmentSession(app._environment_settings, app._activate_environment)
    return app


@pytest.mark.anyio
async def test_environment_switch_separates_history_and_preserves_session_ports(host, tmp_path):
    env, sessions, conversation = host.environment, host.local_sessions, host.conversation
    assert await env.connect(None, Mock(), restore=True) is None
    host._environment_settings._auth.token.assert_awaited_once_with(ORIGIN)
    assert not env.remote and not sessions.remote
    assert not (tmp_path / "environment.json").exists()
    local = conversation.snapshot()
    await conversation.bind(**local)
    connection = SimpleNamespace(close=AsyncMock())
    sessions.connections[local["cid"], local["sid"]] = connection

    progress = Mock()
    assert await env.connect("browser", progress, restore=False) is None
    progress.assert_called_once_with(None)
    connection.close.assert_awaited_once()
    assert sessions is host.local_sessions and sessions.remote and env.remote
    assert conversation.history is sessions.history and not sessions.history.recent()
    assert env.server_url == ORIGIN
    assert json.loads((tmp_path / "environment.json").read_text()) == {"remote": True}
    cloud = conversation.snapshot()
    assert cloud != local
    await conversation.bind(**cloud)
    path = Path(sessions.path(cloud["sid"]))
    assert path.is_relative_to(sessions.runtime.home)
    assert await env.connect(None, Mock(), restore=False) is None
    assert conversation.snapshot() == cloud

    save_service_config(host.config, {"domain": "https://another.example"})
    assert await env.connect("device", Mock(), restore=False) is None
    assert not sessions.history.recent()
    assert not path.is_relative_to(sessions.runtime.home)
    await env.switch_local()
    assert sessions.runtime is host._local_runtime
    assert [row["sid"] for row in sessions.history.recent()] == [local["sid"]]
    save_service_config(host.config, {"domain": ORIGIN})
    assert await env.connect(None, Mock(), restore=False) is None
    assert [row["sid"] for row in sessions.history.recent()] == [cloud["sid"]]
    assert path.is_file()
    host._environment_settings._auth.logout.assert_not_awaited()
    await env.sign_out()
    host._environment_settings._auth.logout.assert_awaited_once_with(ORIGIN)
    assert not env.remote and not sessions.remote
    assert host._environment_settings.load() == EnvironmentChoice(False, ORIGIN)


@pytest.mark.anyio
async def test_restore_is_lazy_and_does_not_run_locally_when_login_expires(host):
    host._environment_settings.save(EnvironmentChoice(True, ORIGIN))
    host._environment_settings._auth.token.return_value = None
    assert await host.environment.connect(None, Mock(), restore=True) == SignInRequired(ORIGIN)
    assert not host.local_sessions.remote
    assert await host.environment.connect("browser", Mock(), restore=True) is None
    host._environment_settings._auth.login.assert_awaited_once()
    assert host._environment_settings._auth.login.await_args.args[:2] == (ORIGIN, "browser")
    assert host.environment.remote and host.local_sessions.remote
    NativeRuntime.probe.assert_not_awaited()
    host._environment_settings._auth.token.assert_awaited_once_with(ORIGIN)
    with pytest.raises(EnvironmentSwitchError, match="/env"):
        await host.local_sessions.runtime.token_provider(None)
    assert await host.environment.connect(None, Mock(), restore=False) == SignInRequired(ORIGIN)
    assert host.environment.remote and host.local_sessions.remote


@pytest.mark.anyio
async def test_cancelled_or_failed_switch_keeps_old_target_and_conversation(host):
    env = host.environment
    original = host.conversation.snapshot()
    await host.conversation.bind(**original)
    for failure in [asyncio.CancelledError(), OSError("secret")]:
        NativeRuntime.probe.side_effect = failure
        with pytest.raises((asyncio.CancelledError, EnvironmentSwitchError)) as error:
            await env.connect("device", Mock(), restore=False)
        assert "secret" not in str(error.value)
        assert host.conversation.snapshot() == original
        assert not env.remote and not host.local_sessions.remote
        assert not host._environment_settings.path.exists()
    host.local_sessions.active_threads["thread"] = ("turn", Mock())
    with pytest.raises(EnvironmentSwitchError, match="current turn"):
        await env.connect(None, Mock(), restore=False)


@pytest.mark.anyio
async def test_expired_cached_login_reopens_sign_in_only_after_challenge(host):
    host._environment_settings._auth.token.side_effect = ["cached", None]
    NativeRuntime.probe.side_effect = RuntimeError("unauthorized")
    assert await host.environment.connect(None, Mock(), restore=False) == SignInRequired(ORIGIN)
    assert not host.environment.remote and not host.local_sessions.remote


@pytest.mark.anyio
async def test_failed_save_preserves_previous_choice_and_runtime(host, monkeypatch):
    env = host.environment
    assert await env.connect(None, Mock(), restore=False) is None
    previous = host.local_sessions.runtime
    settings = host._environment_settings
    monkeypatch.setattr("infrastructure.config.private_state.os.replace", Mock(side_effect=PermissionError))
    with pytest.raises(EnvironmentSwitchError, match="Cannot save"):
        await env.switch_local()
    assert settings.load() == EnvironmentChoice(True, ORIGIN)
    assert env.remote and host.local_sessions.runtime is previous


@pytest.mark.anyio
async def test_startup_uses_builtin_and_ignores_stale_address(host):
    settings = host._environment_settings
    settings.path.write_text('{"remote":true,"server_url":"https://stale.example"}', encoding="utf-8")
    save_service_config(host.config, {"domain": ""})
    assert await host.environment.connect(None, Mock(), restore=True) is None
    settings._auth.token.assert_awaited_once_with(config.DOMAIN)
    assert host.environment.server_url == config.DOMAIN
    assert host.local_sessions.remote
    NativeRuntime.probe.assert_not_awaited()


@pytest.mark.anyio
async def test_invalid_service_is_not_replaced_with_default(host):
    save_service_config(host.config, {"domain": "http://insecure.example"})
    with pytest.raises(EnvironmentSwitchError, match="Preferences"):
        await host.environment.connect(None, Mock(), restore=True)
    host._environment_settings._auth.token.assert_not_awaited()


@pytest.mark.parametrize("data", ["{", '{"remote":1}', '{}'])
def test_broken_user_selection_fails_closed(tmp_path, data):
    settings = EnvironmentSettings(tmp_path, ConfigSession(ConfigStore(tmp_path / "config.toml")))
    settings.path.write_text(data, encoding="utf-8")
    with pytest.raises(EnvironmentSwitchError, match="Cannot restore"):
        settings.load()
