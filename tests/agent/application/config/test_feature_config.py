import pytest

from infrastructure.config.schema import (
    ConfigValidationError,
    normalize_config,
    parse_config_override,
)
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore
from agent.application.config.settings import FeatureSettings


def test_feature_settings_use_normalized_defaults() -> None:
    config = normalize_config({})

    assert config["features"] == {
        "js_repl": True,
        "computer": True,
        "subagents": False,
        "exec_permission_approvals": False,
        "request_permissions_tool": False,
    }
    assert FeatureSettings.from_config(config) == FeatureSettings()


def test_feature_settings_read_explicit_config() -> None:
    config = normalize_config({
        "features": {
            "js_repl": False,
            "computer": False,
            "subagents": False,
            "exec_permission_approvals": False,
            "request_permissions_tool": False,
        },
    })

    assert FeatureSettings.from_config(config) == FeatureSettings(
        js_repl=False,
        computer=False,
        subagents=False,
        exec_permission_approvals=False,
        request_permissions_tool=False,
    )


def test_optional_tool_features_can_be_enabled_explicitly() -> None:
    config = normalize_config({
        "features": {
            "js_repl": True,
            "computer": True,
            "subagents": True,
        },
    })

    assert FeatureSettings.from_config(config).js_repl is True
    assert FeatureSettings.from_config(config).computer is True
    assert FeatureSettings.from_config(config).subagents is True


@pytest.mark.parametrize(
    ("features", "message"),
    [
        ({"js_repl": 1}, "features.js_repl must be a boolean"),
        ({"computer": "yes"}, "features.computer must be a boolean"),
        ({"subagents": "yes"}, "features.subagents must be a boolean"),
        ({"unknown": True}, "unknown features key"),
    ],
)
def test_invalid_feature_settings_are_rejected(features, message) -> None:
    with pytest.raises(ConfigValidationError, match=message):
        normalize_config({"features": features})


@pytest.mark.parametrize(("feature", "enabled"), [("js_repl", False), ("computer", False)])
def test_feature_switch_supports_temporary_cli_override(tmp_path, feature: str, enabled: bool) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    session = ConfigSession(
        store,
        (parse_config_override(f"features.{feature}={str(enabled).lower()}"),),
    )

    resolution = session.resolve()

    assert resolution.config["features"][feature] is enabled
    assert store.read_raw()["features"][feature] is True
