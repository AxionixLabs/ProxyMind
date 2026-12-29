# -*- coding: utf-8 -*-

import asyncio

import httpx
import pytest

from metadata import const
from infrastructure.config.session import ConfigSession
from infrastructure.config.schema import config_override
from infrastructure.config.store import ConfigStore
from infrastructure.config.preferences import config_to_preferences
from infrastructure.errors import AppError
from protocol.client.payload import request_llm_conf
from infrastructure.config.providers import (
    SUPPORTED_PROVIDER_OPTIONS,
    SUPPORTED_ROUTE_NAMES,
    default_route_for_kind,
)
from infrastructure.services.configuration_host.app import create_app
from infrastructure.services.configuration_host.lifecycle import ConfigServiceRuntime
from infrastructure.services.configuration_host.page import (
    asset_root,
    render_page,
)
from infrastructure.services.configuration_host.storage import (
    create_provider,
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

    assert {"/", "/pref", "/agent"} <= paths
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
    providers = {
        option["value"]: option["label"]
        for option in SUPPORTED_PROVIDER_OPTIONS
    }
    page = render_page("index.html").body.decode("utf-8")

    assert providers["anthropic"] == "Anthropic"
    assert "messages" in SUPPORTED_ROUTE_NAMES
    assert default_route_for_kind("anthropic") == "messages"
    assert 'id="provider-editor"' in page
    assert 'class="provider-grid"' in page
    assert 'id="provider-search"' in page
    assert 'id="provider-kind-filter"' in page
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
    assert not (asset_root() / "agent.html").exists()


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
    assert '<span class="resonance-local">Local client</span>' in page
    assert "Connect in North &amp; South Web" in page
    assert f"<code>{const.APP_NAME} agent listen</code>" in page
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
        for route in ("/pref", "/agent"):
            response = await client.get(route)
            assert response.status_code == 200
            assert response.text == root.text
        for name in ("awareness.js", "preferences.js", "scene.js", "agent.js", "awareness.css", "navigation.js", "confirmation.js", "ocean.js", "control-policy.js"):
            assert (await client.get(f"/static/{name}")).status_code == 200
    assert 'id="consciousness"' in root.text
    assert 'id="ocean"' in root.text
    for domain in ("models", "service", "tools", "agent"):
        assert f'id="{domain}"' in root.text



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


def test_provider_profiles_are_independent_and_secrets_are_redacted(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    session = ConfigSession(store)

    create_provider(session, {
        "id": "claude-main",
        "name": "claude-main",
        "kind": "anthropic",
        "model": "claude-test",
        "api_key": "sk-ant-test",
    })
    pref = set_active_provider(session, "claude-main")

    claude = next(item for item in pref["providers"] if item["id"] == "claude-main")
    assert pref["active_provider"] == "claude-main"
    assert claude["route"] == "messages"
    assert claude["api_key_configured"] is True
    assert "api_key" not in claude
    assert store.read_raw()["model_providers"]["claude-main"]["route"] == (
        "messages"
    )
    request = request_llm_conf(config_to_preferences(session.load()))["primary"]
    assert request["provider"] == "anthropic"
    assert set(request) == {
        "provider",
        "route",
        "model",
        "apikey",
        "base_url",
        "reasoning_effort",
    }

    update_provider(session, "claude-main", {"model": "claude-next"})
    raw = store.read_raw()["model_providers"]
    assert raw["claude-main"]["model"] == "claude-next"
    assert raw["claude-main"]["api_key"] == "sk-ant-test"
    assert "openai-main" in raw


def test_incomplete_provider_cannot_be_activated(tmp_path) -> None:
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))
    create_provider(session, {
        "id": "local",
        "name": "local",
        "kind": "openai_compatible",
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
            "kind": "openai_compatible",
            "model": "local-test",
            "api_key": "secret-test",
        })
        assert created.status_code == 200
        local = next(
            item for item in created.json()["data"]["providers"]
            if item["id"] == "local-main"
        )
        assert local["api_key_configured"] is True
        assert "api_key" not in local

        preserved = await client.patch(
            "/api/pref/providers/local-main",
            json={"model": "local-next", "api_key": ""},
        )
        assert preserved.status_code == 200
        assert store.read_raw()["model_providers"]["local-main"]["api_key"] == (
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
            json={"clear_api_key": True},
        )
        assert cleared.status_code == 200
        local = next(
            item for item in cleared.json()["data"]["providers"]
            if item["id"] == "local-main"
        )
        assert local["api_key_configured"] is False

        deleted = await client.delete("/api/pref/providers/openai-main")
        assert deleted.status_code == 200
        assert [
            item["id"] for item in deleted.json()["data"]["providers"]
        ] == ["local-main"]


@pytest.mark.anyio
async def test_provider_api_rejects_invalid_kind_route_pair(tmp_path) -> None:
    app = create_app(ConfigSession(ConfigStore(tmp_path / "config.toml")))
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        response = await client.post("/api/pref/providers", json={
            "id": "claude-main",
            "name": "Claude",
            "kind": "anthropic",
            "route": "responses",
            "model": "claude-test",
        })

    assert response.status_code == 400
    assert response.json()["detail"] == (
        "route is not supported by anthropic: responses"
    )


@pytest.mark.anyio
async def test_service_domain_save_roundtrip_and_invalid_payload_preserves_config(tmp_path):
    store = ConfigStore(tmp_path / "config.toml")
    app = create_app(ConfigSession(store))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        domain = "http://192.168.2.83:8080"
        saved = await client.put("/api/service-config", json={"domain": domain + "/"})
        assert saved.status_code == 200
        assert saved.json()["data"]["domain"] == domain
        assert store.read_raw()["service"]["domain"] == domain
        for payload in ({}, {"domain": None}, {"domain": "example.com"},
                        {"domain": "https://user:pass@example.com"}, {"domain": "http://example.com:99999"}):
            rejected = await client.put("/api/service-config", json=payload)
            assert rejected.status_code == 400
            assert (await client.get("/api/service-config")).json()["data"]["domain"] == domain
        cleared = await client.put("/api/service-config", json={"domain": ""})
        assert cleared.status_code == 200
        assert cleared.json()["data"]["domain"] == ""
        assert store.read_raw()["service"]["domain"] == ""


@pytest.mark.anyio
async def test_service_domain_save_reports_cli_shadow_before_write(tmp_path):
    store = ConfigStore(tmp_path / "config.toml")
    store.ensure()
    session = ConfigSession(store, (config_override(("service", "domain"), "https://override.example.com"),))
    before = store.read_raw()
    app = create_app(session)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        blocked = await client.put("/api/service-config", json={"domain": "https://new.example.com"})
        assert blocked.status_code == 400
        assert "shadowed" in blocked.json()["detail"]
        assert store.read_raw() == before
        assert (await client.get("/api/service-config")).json()["data"]["domain"] == "https://override.example.com"
