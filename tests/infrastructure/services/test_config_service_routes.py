# -*- coding: utf-8 -*-

import asyncio
import json
from unittest.mock import patch

import httpx
import pytest

from metadata import const
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore
from infrastructure.config.preferences import config_to_preferences
from infrastructure.config.schema import parse_config_override
from infrastructure.errors import AppError
from infrastructure.config.providers import WIRE_APIS
from infrastructure.services.configuration_host.app import create_app
from infrastructure.services.configuration_host.lifecycle import ConfigServiceRuntime
from infrastructure.services.configuration_host.page import (
    asset_root,
    render_page,
)
from infrastructure.services.configuration_host.storage import (
    create_provider,
    delete_provider,
    load_pref,
    set_active_provider,
    update_provider,
)


@pytest.mark.anyio
async def test_parallel_clients_own_separate_config_listeners(tmp_path):
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))
    first = ConfigServiceRuntime(session)
    second = ConfigServiceRuntime(session)
    try:
        await asyncio.gather(first.start(), second.start())
        assert first.address != second.address
        assert await first.probe_ready() and await second.probe_ready()
        busy = ConfigServiceRuntime(session, preferred_port=first.address.port, port_scan_limit=1)
        with pytest.raises(AppError, match="no available port"):
            await busy.start()
        await second.stop()
        assert await first.probe_ready()
        await second.start()
        assert first.address != second.address and await second.probe_ready()
    finally:
        await second.stop()
        await first.stop()


def test_config_service_exposes_only_active_pages(tmp_path) -> None:
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))
    app = create_app(session)

    paths = {route.path for route in app.routes}

    assert {"/", "/preferences"} <= paths
    assert "/pref" not in paths
    assert {
        "/api/pref/providers",
        "/api/pref/providers/{provider_id}",
        "/api/pref/active-provider",
    } <= paths
    assert "/code" not in paths


def test_configuration_assets_prefer_packaged_web_directory(
    tmp_path,
    monkeypatch,
) -> None:
    executable = tmp_path / "sample.exe"
    executable.write_bytes(b"binary")
    packaged_web = tmp_path / "web"
    packaged_web.mkdir()

    import infrastructure.services.configuration_host.page as page_module

    monkeypatch.setattr(page_module.sys, "executable", str(executable))

    assert asset_root() == packaged_web


def test_anthropic_provider_is_available_in_config_and_page() -> None:
    page = render_page("index.html").body.decode("utf-8")
    assert "anthropic" in WIRE_APIS
    assert 'id="wire-api"' in page
    assert 'id="provider-editor"' in page
    assert 'class="provider-grid"' in page
    assert 'id="provider-search"' in page
    assert 'id="wire-filter"' in page
    assert 'id="provider-status-filter"' in page
    assert 'id="confirm-dialog"' in page
    assert "provider-add-card" not in page
    assert "domain-panel" not in page
    assert "panel-skin" not in page
    assert 'data-phase="sleep"' in page
    assert "/static/awareness.css" in page
    assert "/static/awareness.js" in page
    script = (asset_root() / "static" / "preferences.js").read_text(encoding="utf-8")
    assert "requestConfirmation" in script
    assert "createConfirmation" in script
    assert "if (!confirm(" not in script
    assert not (asset_root() / "pref.html").exists()


@pytest.mark.anyio
async def test_display_name_is_escaped_and_shared_by_manifest(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(const, "APP_DESC", "North & South")
    app = create_app(ConfigSession(ConfigStore(tmp_path / "config.toml")))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        page = (await client.get("/")).text
        manifest = await client.get("/static/site.webmanifest")
    assert "<title>North &amp; South</title>" in page
    assert 'aria-label="Awaken North &amp; South"' in page
    assert "__APP_" not in page
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    assert manifest.json()["name"] == manifest.json()["short_name"] == "North & South"
    assert len(manifest.json()["icons"]) == 2


@pytest.mark.anyio
async def test_configuration_domains_share_single_document(tmp_path) -> None:
    app = create_app(ConfigSession(ConfigStore(tmp_path / "config.toml")))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        root = await client.get("/")
        response = await client.get("/preferences")
        assert response.status_code == 200
        assert response.text == root.text
        for name in ("awareness.js", "preferences.js", "scene.js", "awareness.css", "navigation.js", "confirmation.js", "ocean.js", "control-policy.js"):
            assert (await client.get(f"/static/{name}")).status_code == 200
    assert 'id="consciousness"' in root.text
    assert 'id="ocean"' in root.text
    assert 'id="models"' in root.text
    assert root.text.count('class="domain-branch"') == 1


@pytest.mark.anyio
async def test_configuration_version_uses_product_metadata(tmp_path) -> None:
    app = create_app(ConfigSession(ConfigStore(tmp_path / "config.toml")))
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        response = await client.get("/version")

    assert response.status_code == 200
    assert response.json()["version"] == const.APP_VERSION


def test_provider_choices_are_independent_and_secrets_are_redacted(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    session = ConfigSession(store)

    create_provider(session, {
        "id": "claude-main",
        "name": "claude-main",
        "wire_api": "anthropic",
        "model": "claude-test",
        "experimental_bearer_token": "sk-ant-test",
    })
    pref = set_active_provider(session, "claude-main")

    claude = next(item for item in pref["providers"] if item["id"] == "claude-main")
    assert pref["active_provider"] == "claude-main"
    assert claude["wire_api"] == "anthropic"
    assert claude["token_configured"] is True
    assert "experimental_bearer_token" not in claude
    assert store.read_raw()["model_providers"]["claude-main"]["wire_api"] == "anthropic"
    assert config_to_preferences(session.load())["model"] == "claude-test"
    assert "sk-ant-test" not in str(pref)

    update_provider(session, "claude-main", {"model": "claude-next"})
    raw = store.read_raw()["model_providers"]
    assert store.read_raw()["model"] == "claude-next"
    assert "model" not in raw["claude-main"]
    assert "sk-ant-test" not in (tmp_path / "config.providers.json").read_text()
    assert raw["claude-main"]["experimental_bearer_token"] == "sk-ant-test"
    assert "openai-main" in raw


def test_settings_editor_inherits_effort_and_keeps_model_options_inline(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    session = ConfigSession(store)
    session.update_user({("model_reasoning_effort",): "high"})
    assert load_pref(session)["model_reasoning_effort"] == "high"
    create_provider(session, {
        "id": "work", "name": "Work", "model": "model.1", "context_window": 8192,
    })
    set_active_provider(session, "work")
    assert session.load()["model_reasoning_effort"] == "high"
    assert store.read_raw()["model_reasoning_effort"] == "high"
    update_provider(session, "work", {"model_reasoning_effort": "low", "image_input": True})
    assert session.load()["model_reasoning_effort"] == "low"
    update_provider(session, "work", {"model_reasoning_effort": "high", "apply_patch": False})
    text = store.path.read_text(encoding="utf-8")
    assert text.count("model_reasoning_effort") == 1
    assert 'model_provider = "work"' in text
    assert 'model = "model.1"' in text
    assert 'models."model.1" = { context_window = 8192, image_input = true, apply_patch = false }' in text
    assert "[profiles." not in text and "[model_providers.work.models" not in text
    assert "\n\n\n" not in text
    delete_provider(session, "openai-main")
    assert session.load()["model_reasoning_effort"] == "high"


def test_inactive_edits_and_cli_overrides_do_not_leak_between_providers(tmp_path):
    store = ConfigStore(tmp_path / "config.toml")
    session = ConfigSession(store)
    session.update_user({("model",): "main.1", ("model_reasoning_effort",): "low"})
    create_provider(session, {"id": "second", "model": "second.1", "model_reasoning_effort": "high"})
    update_provider(session, "second", {"model": "second.2"})
    assert session.load()["model"] == "main.1"
    overridden = ConfigSession(store, overrides=(
        parse_config_override('model="temporary"'),
        parse_config_override('model_reasoning_effort="xhigh"'),
    ))
    set_active_provider(overridden, "second")
    assert overridden.load()["model"] == "temporary"
    assert session.load()["model"] == "second.2"
    assert session.load()["model_reasoning_effort"] == "high"
    set_active_provider(ConfigSession(ConfigStore(store.path)), "openai-main")
    raw = store.read_raw()
    assert (raw["model"], raw["model_reasoning_effort"]) == ("main.1", "low")
    assert "profile" not in raw and "profiles" not in raw
    state = tmp_path / "config.providers.json"
    assert json.loads(state.read_text()) == {
        "openai-main": {"model": "main.1", "effort": "low"},
        "second": {"model": "second.2", "effort": "high"},
    }
    delete_provider(session, "second")
    assert "second" not in json.loads(state.read_text())
    create_provider(session, {"id": "second"})
    with pytest.raises(ValueError, match="incomplete"):
        set_active_provider(session, "second")


def test_invalid_edit_or_switch_preserves_root_and_local_memory(tmp_path):
    store = ConfigStore(tmp_path / "config.toml")
    session = ConfigSession(store)
    session.update_user({("model",): "original", ("model_auto_compact_token_limit",): 5000})
    create_provider(session, {"id": "tiny", "model": "tiny.1", "context_window": 4000})
    state = tmp_path / "config.providers.json"
    original = store.path.read_bytes(), state.read_bytes()
    with pytest.raises(ValueError, match="smaller"):
        set_active_provider(session, "tiny")
    with pytest.raises(ValueError, match="wire_api"):
        update_provider(session, "tiny", {"model": "other", "wire_api": "invalid"})
    with pytest.raises(ValueError, match="model_reasoning_effort"):
        update_provider(session, "tiny", {"model_reasoning_effort": "invalid"})
    assert (store.path.read_bytes(), state.read_bytes()) == original


def test_state_directory_is_separate_and_missing_effort_stays_unset(tmp_path):
    path = tmp_path / "config.toml"
    state = tmp_path / "state"
    store = ConfigStore(path)
    session = ConfigSession(store)
    session.update_user({("model",): "main.1"}, delete_paths=[("model_reasoning_effort",)])
    with (
        patch("infrastructure.config.preferences.default_config_path", return_value=path),
        patch("infrastructure.config.preferences.default_state_home", return_value=state),
    ):
        create_provider(session, {"id": "second", "model": "other", "model_reasoning_effort": "high"})
        memory = state / "provider-selections.json"
        assert memory.is_file() and not (tmp_path / "config.providers.json").exists()
        set_active_provider(session, "second")
        set_active_provider(ConfigSession(ConfigStore(path)), "openai-main")
        assert "model_reasoning_effort" not in store.read_raw()
        memory.write_bytes(b"invalid")
        assert load_pref(session)["active_provider"] == "openai-main"
        with pytest.raises(ValueError, match="incomplete"):
            set_active_provider(session, "second")


def test_incomplete_provider_cannot_be_activated(tmp_path) -> None:
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))
    create_provider(session, {
        "id": "local",
        "name": "local",
        "wire_api": "chat",
    })

    with pytest.raises(
        ValueError,
        match="provider is incomplete: local",
    ):
        set_active_provider(session, "local")

    assert load_pref(session)["active_provider"] == "openai-main"


@pytest.mark.anyio
async def test_provider_api_covers_secret_and_lifecycle_semantics(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    app = create_app(ConfigSession(store))
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        created = await client.post("/api/pref/providers", json={
            "id": "local-main",
            "name": "Local Main",
            "wire_api": "chat",
            "model": "local-test",
            "experimental_bearer_token": "secret-test",
        })
        assert created.status_code == 200
        local = next(
            item for item in created.json()["data"]["providers"]
            if item["id"] == "local-main"
        )
        assert local["token_configured"] is True
        assert "experimental_bearer_token" not in local

        preserved = await client.patch(
            "/api/pref/providers/local-main",
            json={"model": "local-next", "experimental_bearer_token": ""},
        )
        assert preserved.status_code == 200
        assert store.read_raw()["model_providers"]["local-main"]["experimental_bearer_token"] == (
            "secret-test"
        )

        blocked = await client.delete("/api/pref/providers/openai-main")
        assert blocked.status_code == 400
        assert "select another provider" in blocked.json()["detail"]

        activated = await client.put(
            "/api/pref/active-provider",
            json={"provider": "local-main"},
        )
        assert activated.status_code == 200
        assert activated.json()["data"]["active_provider"] == "local-main"

        cleared = await client.patch(
            "/api/pref/providers/local-main",
            json={"clear_token": True},
        )
        assert cleared.status_code == 200
        local = next(
            item for item in cleared.json()["data"]["providers"]
            if item["id"] == "local-main"
        )
        assert local["token_configured"] is False

        deleted = await client.delete("/api/pref/providers/openai-main")
        assert deleted.status_code == 200
        assert [
            item["id"] for item in deleted.json()["data"]["providers"]
        ] == ["local-main"]


@pytest.mark.anyio
async def test_provider_api_rejects_invalid_wire_api(tmp_path) -> None:
    app = create_app(ConfigSession(ConfigStore(tmp_path / "config.toml")))
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        response = await client.post("/api/pref/providers", json={
            "id": "claude-main",
            "name": "Claude",
            "wire_api": "invalid",
            "model": "claude-test",
        })

    assert response.status_code == 400
    assert "wire_api" in response.json()["detail"]


@pytest.mark.anyio
async def test_model_preferences_do_not_expose_service_settings(tmp_path):
    store = ConfigStore(tmp_path / "config.toml")
    app = create_app(ConfigSession(store))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        snapshot = (await client.get("/api/pref")).json()["data"]
        assert set(snapshot) == {
            "active_provider", "wire_apis", "providers", "model_reasoning_effort", "model_auto_compact_token_limit",
        }
        assert (await client.get("/api/service-config")).status_code == 404
        assert (await client.put("/api/pref", json={})).status_code == 405
