import httpx
import pytest

from infrastructure.config.preferences import config_to_preferences
from infrastructure.config.schema import (
    ConfigValidationError,
    normalize_config,
)
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore
from infrastructure.services.configuration_host.app import create_app
from infrastructure.services.configuration_host.storage import (
    create_provider,
    set_active_provider,
    update_provider,
)


def test_profile_context_settings_reach_active_preferences(tmp_path):
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))
    create_provider(session, {
        "id": "model-a", "name": "Model A", "model": "model-a",
        "context_window": 128000, "model_auto_compact_token_limit": 90000,
        "apply_patch": False, "image_input": True,
    })
    set_active_provider(session, "model-a")
    pref = config_to_preferences(session.load())
    primary = pref["model_providers"]["model-a"]["models"]["model-a"]
    assert primary["context_window"] == 128000
    assert primary["image_input"] is True
    assert primary["apply_patch"] is False
    assert pref["model_auto_compact_token_limit"] == 90000
    result = update_provider(session, "model-a", {
        "context_window": 64000,
        "model_auto_compact_token_limit": None,
        "image_input": None, "apply_patch": True,
    })
    profile = next(item for item in result["providers"] if item["id"] == "model-a")
    assert "model_auto_compact_token_limit" not in profile
    assert profile["context_window"] == 64000
    assert "image_input" not in profile
    assert profile["apply_patch"] is True
    for key, value in (("image_input", "false"), ("apply_patch", 1)):
        with pytest.raises(ValueError, match=key):
            update_provider(session, "model-a", {key: value})
    assert "model_auto_compact_token_limit" not in session.store.read_raw()


@pytest.mark.anyio
@pytest.mark.parametrize("window", [None, 1050000])
async def test_preferences_html_payload_can_save_with_unset_optional_context_fields(tmp_path, window):
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(session)), base_url="http://test",
    ) as client:
        profile = {
            "id": "OpenAI", "name": "OpenAI", "model": "gpt-test",
            "wire_api": "responses", "model_reasoning_effort": "medium", "experimental_bearer_token": "",
            "clear_token": False, "base_url": "",
        }
        response = await client.post("/api/pref/providers", json=profile)
        assert response.status_code == 200
        payload = {
            **profile, "context_window": window, "model_auto_compact_token_limit": None,
        }
        for _ in range(2):
            response = await client.patch("/api/pref/providers/OpenAI", json=payload)
            assert response.status_code == 200, response.text
        response = await client.get("/api/pref")
        saved_profile = next(item for item in response.json()["data"]["providers"] if item["id"] == "OpenAI")
        stored = session.store.read_raw()["model_providers"]["OpenAI"]
        for result in (saved_profile, stored.get("models", {}).get("gpt-test", {})):
            assert "model_auto_compact_token_limit" not in result
            if window is None:
                assert "context_window" not in result
            else:
                assert result["context_window"] == window


@pytest.mark.anyio
async def test_preferences_http_rejects_invalid_policy_without_mutating_profile(tmp_path):
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(session)), base_url="http://test",
    ) as client:
        response = await client.post("/api/pref/providers", json={
            "id": "model-a", "name": "Model A", "model": "model-a",
            "context_window": 128000, "model_auto_compact_token_limit": 90000,
        })
        assert response.status_code == 200
        set_active_provider(session, "model-a")
        saved = session.store.read_raw()
        response = await client.patch("/api/pref/providers/model-a", json={
            "context_window": 64000,
        })
        assert response.status_code == 400
        assert session.store.read_raw() == saved
        response = await client.patch("/api/pref/providers/model-a", json={
            "context_window": 64000, "model_auto_compact_token_limit": None,
        })
        assert response.status_code == 200
        profile = next(item for item in response.json()["data"]["providers"] if item["id"] == "model-a")
        assert profile["context_window"] == 64000
        assert "model_auto_compact_token_limit" not in profile


@pytest.mark.parametrize("field", ["model_context_window", "model_auto_compact_token_limit"])
@pytest.mark.parametrize("value", [0, -1, True, 12.5, "128000"])
def test_invalid_profile_context_setting_is_rejected(field, value):
    with pytest.raises(ConfigValidationError, match=field):
        normalize_config({field: value})


def test_threshold_cannot_exceed_configured_window():
    with pytest.raises(ConfigValidationError, match="smaller"):
        normalize_config({"model_context_window": 64000, "model_auto_compact_token_limit": 90000})
