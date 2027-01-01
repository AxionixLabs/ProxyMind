# -*- coding: utf-8 -*-

"""验证配置 schema、provider 引用与兼容性拒绝规则。"""


import pytest

from infrastructure.config.schema import (
    ConfigValidationError,
    normalize_config,
    parse_config_override,
)
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore


def test_invalid_provider_option_names_the_qualified_field_once() -> None:
    with pytest.raises(ConfigValidationError) as failure:
        normalize_config({"model_providers": {"demo": {"models": {"a": {"image_input": 0}}}}})
    assert str(failure.value) == "model_providers.demo.models.a.image_input: Input should be a valid boolean"


def test_invalid_provider_limits_identify_both_fields_without_nested_messages() -> None:
    with pytest.raises(ConfigValidationError) as failure:
        normalize_config({"model_context_window": 20, "model_auto_compact_token_limit": 30})
    assert str(failure.value) == (
        "model_auto_compact_token_limit must be smaller than the context window"
    )


def test_unknown_config_field_is_rejected() -> None:
    with pytest.raises(ConfigValidationError, match="config.typo"):
        normalize_config({"typo": True})


def test_network_access_is_normalized_as_a_root_permission_field() -> None:
    assert normalize_config({})["network_access"] == "restricted"
    assert normalize_config({"network_access": "enabled"})[
        "network_access"
    ] == "enabled"

    with pytest.raises(ConfigValidationError, match="network_access"):
        normalize_config({"network_access": "open"})


def test_removed_approval_reviewer_is_rejected() -> None:
    with pytest.raises(ConfigValidationError, match="approvals_reviewer"):
        normalize_config({"approvals_reviewer": "guardian_subagent"})


def test_default_config_uses_native_root_selection(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")

    raw = store.read_raw()

    assert raw["model_provider"] == "openai-main"
    assert raw["model_providers"]["openai-main"] == {
        "name": "openai-main", "wire_api": "responses", "base_url": "",
    }
    assert raw["model"] == ""
    assert raw["model_reasoning_effort"] == "medium"


@pytest.mark.parametrize("field", [
    "kind", "route", "api_key", "model", "model_reasoning_effort", "reasoning_effort", "image_input",
])
def test_removed_provider_fields_are_rejected(field):
    with pytest.raises(ConfigValidationError, match=field):
        normalize_config({"model_providers": {"demo": {field: "invalid"}}})


def test_native_model_selection_preserves_precise_model_ids():
    raw = {
        "model_provider": "custom", "model": "a.2", "model_reasoning_effort": "high",
        "model_providers": {"custom": {"wire_api": "anthropic", "models": {"a.2": {"context_window": 5000}}}},
    }
    config = normalize_config(raw)
    assert config["model"] == "a.2"
    assert config["model_provider"] == "custom"
    assert config["model_reasoning_effort"] == "high"
    assert config["model_providers"] == raw["model_providers"]
    for key, value in (("profile", "work"), ("profiles", {"work": {"model": "other"}})):
        with pytest.raises(ConfigValidationError, match="unknown config key"):
            normalize_config({**raw, key: value})
    with pytest.raises(ConfigValidationError):
        parse_config_override('profiles.work.model="other"')
    with pytest.raises(ConfigValidationError, match="wire_api"):
        normalize_config({"model_providers": {"demo": {"wire_api": "messages"}}})
    with pytest.raises(ConfigValidationError, match="provider id"):
        normalize_config({"model_providers": {"invalid.profile": {}}})
    with pytest.raises(ConfigValidationError, match="unknown provider"):
        normalize_config({"model_provider": "missing"})


def test_profile_overlay_can_select_and_partially_override_provider(tmp_path):
    store = ConfigStore(tmp_path / "config.toml")
    store.update({("model_providers", "claude-main", "name"): "Claude"})
    (tmp_path / "work.config.toml").write_text(
        'model_provider = "claude-main"\nmodel = "claude-test"\n'
        '[model_providers.claude-main]\nwire_api = "anthropic"\n', encoding="utf-8",
    )
    config = ConfigSession(store, profile="work").load()
    assert config["model_provider"] == "claude-main"
    assert config["model_providers"]["claude-main"] == {"name": "Claude", "wire_api": "anthropic"}


def test_native_cli_overrides_do_not_modify_saved_selection(tmp_path):
    store = ConfigStore(tmp_path / "config.toml")
    store.update({
        ("model",): "saved",
        ("model_provider",): "openai-main",
        ("model_reasoning_effort",): "medium",
    })
    session = ConfigSession(store, overrides=(
        parse_config_override('model="temporary"'),
        parse_config_override('model_reasoning_effort="high"'),
    ))
    assert session.load()["model"] == "temporary"
    assert session.load()["model_reasoning_effort"] == "high"
    assert ConfigSession(store).load()["model"] == "saved"
    assert store.read_raw()["model_reasoning_effort"] == "medium"
