# -*- coding: utf-8 -*-

"""验证用户配置文档持久化与 profile 覆盖语义。"""


import json
import os
import tomllib
from unittest.mock import patch

import pytest
from infrastructure.config.schema import (
    ConfigValidationError,
    config_override,
    normalize_config,
    parse_config_override,
)
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import (
    ConfigStore,
    ConfigStoreError,
)
from infrastructure.config.layers import (
    PROJECT_CONFIG_DIR,
    ConfigResolver,
)
from infrastructure.hooks.discovery import HOOKS_FILE_NAME
from agent.domain.hooks import HOOK_EVENT_CONFIG_SPECS


def test_invalid_update_does_not_replace_user_document(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    session = ConfigSession(store)
    session.resolve()
    original = store.path.read_text(encoding="utf-8")

    with pytest.raises(ConfigValidationError, match="exactly one"):
        session.update_user({
            ("mcp_servers", "broken", "enabled"): True,
        })

    assert store.path.read_text(encoding="utf-8") == original


def test_removed_model_profiles_are_rejected_without_changing_the_file(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    original = b'profile = "work"\n[profiles.work]\nmodel = "saved"\n'
    store.path.write_bytes(original)
    session = ConfigSession(store)
    with pytest.raises(ConfigValidationError, match="unknown config key"):
        session.load()
    with pytest.raises(ConfigValidationError, match="unknown config key"):
        session.update_user({("model",): "replacement"})
    assert store.path.read_bytes() == original


def test_model_tables_stay_compact_across_updates_and_deletions(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    original = (
        'model_provider = "main"\nmodel = "a.b"\n\n'
        '[model_providers.main]\nname = "Main"\nexperimental_bearer_token = "test-only"\n\n'
        '[model_providers.main.models."a.b"]\ncontext_window = 8192\napply_patch = true\n\n'
        '[features]\ncomputer = false # user setting\n\n'
    )
    store.path.write_text(original, encoding="utf-8")
    store.update({})
    compact = store.path.read_text(encoding="utf-8")
    assert tomllib.loads(compact) == tomllib.loads(original)
    assert compact.index("model = ") < compact.index("[model_providers.main]") < compact.index("[features]")
    assert 'models."a.b" = { context_window = 8192, apply_patch = true }' in compact
    assert "# user setting" in compact
    assert "\n\n\n" not in compact

    store.update({
        ("model_reasoning_effort",): "low",
        ("model_providers", "main", "models", "a.b", "image_input"): False,
        ("model_providers", "main", "models", "new/2.0", "context_window"): 4096,
    })
    store.delete([("model_providers", "main", "models", "a.b", "apply_patch")])
    updated = store.path.read_text(encoding="utf-8")
    assert "[model_providers.main.models" not in updated
    assert 'models."new/2.0" = { context_window = 4096 }' in updated
    raw = tomllib.loads(updated)
    assert raw["model_reasoning_effort"] == "low"
    assert raw["model_providers"]["main"]["models"]["a.b"] == {"context_window": 8192, "image_input": False}
    store.update({("features", "computer"): False})
    assert store.path.read_text(encoding="utf-8") == updated


def test_manual_model_comments_survive_unrelated_saves(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    store.path.write_text(
        'model = "a" # pinned\n\n'
        '[model_providers.main]\nname = "Main"\n\n'
        '[model_providers.main.models.a]\n# local limit\ncontext_window = 4096\n',
        encoding="utf-8",
    )
    store.update({("features", "computer"): False})
    text = store.path.read_text(encoding="utf-8")
    assert 'model = "a" # pinned' in text
    assert "# local limit\ncontext_window = 4096" in text


@pytest.mark.parametrize("rendered", ["[model_providers", 'model = "different"'])
def test_failed_round_trip_leaves_config_intact(tmp_path, rendered) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    original = store.ensure().read_bytes()
    with patch("infrastructure.config.store.tomlkit.dumps", return_value=rendered):
        with pytest.raises(ConfigStoreError, match="serialization"):
            store.update({("model",): "test"})
    assert store.path.read_bytes() == original


def test_config_store_keeps_blank_lines_between_table_sections(
    tmp_path,
) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    store.path.write_text(
        'model_provider = "main"\n'
        '[model_providers.main]\nname = "main"\n'
        '[mcp_servers.playwright]\ncommand = "npx"\n'
        '[features]\ncomputer = true\n'
        '[skills]\nenabled = []\n'
        '[projects]\n',
        encoding="utf-8",
    )

    store.update({
        ("model_providers", "aaa", "name"): "aaa",
        ("model_providers", "aaa", "base_url"): "",
        ("mcp_servers", "review", "command"): "review-server",
        ("projects", "workspace", "trust_level"): "trusted",
    })

    text = store.path.read_text(encoding="utf-8")
    assert 'model_provider = "main"\n\n[model_providers.main]' in text
    assert 'name = "main"\n\n[model_providers.aaa]' in text
    assert 'base_url = ""\n\n[mcp_servers.playwright]' in text
    assert 'command = "npx"\n\n[mcp_servers.review]' in text
    assert (
        'command = "review-server"\n\n'
        '[features]\n'
        'computer = true\n\n'
        '[skills]\n'
        'enabled = []\n\n'
        '[projects]\n\n'
        '[projects.workspace]'
    ) in text
    assert text.endswith('trust_level = "trusted"\n')
    assert not text.endswith("\n\n")

    store.update({("model_providers", "aaa", "name"): "aaa"})
    assert store.path.read_text(encoding="utf-8") == text


def test_config_store_keeps_heading_comments_with_the_next_table(
    tmp_path,
) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    store.path.write_text(
        '[model_providers.main]\nname = "main"\n'
        '# Playwright settings\n'
        '[mcp_servers.playwright]\ncommand = "npx"\n'
        '[projects]\n'
        '# Workspace settings\n'
        '[projects.workspace]\ntrust_level = "trusted"\n',
        encoding="utf-8",
    )

    store.update({("model_providers", "main", "name"): "main"})

    text = store.path.read_text(encoding="utf-8")
    assert (
        'name = "main"\n\n'
        '# Playwright settings\n'
        '[mcp_servers.playwright]'
    ) in text
    assert '# Playwright settings\n\n[mcp_servers.playwright]' not in text
    assert (
        '[projects]\n\n'
        '# Workspace settings\n'
        '[projects.workspace]'
    ) in text


def test_profile_can_switch_mcp_transport(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    store.update({
        ("mcp_servers", "browser"): {
            "command": "browser-server",
            "args": ["--stdio"],
        },
    })
    (tmp_path / "remote.config.toml").write_text(
        "[mcp_servers.browser]\n"
        'url = "https://example.test/mcp"\n',
        encoding="utf-8",
    )

    config = ConfigSession(store, profile="remote").load()

    assert config["mcp_servers"]["browser"] == {
        "url": "https://example.test/mcp",
    }


def test_profile_merges_keymap_actions_and_preserves_explicit_unbinding(
    tmp_path,
) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    store.update({
        ("tui", "keymap", "global", "open_transcript"): "f10",
        ("tui", "keymap", "composer", "submit"): "f11",
        ("tui", "keymap", "composer", "queue"): "tab",
    })
    (tmp_path / "work.config.toml").write_text(
        "[tui.keymap.composer]\n"
        "queue = []\n"
        "[tui.keymap.editor]\n"
        'move_left = "f12"\n',
        encoding="utf-8",
    )

    config = ConfigSession(store, profile="work").load()

    assert config["tui"]["keymap"]["global"]["open_transcript"] == "f10"
    assert config["tui"]["keymap"]["composer"] == {
        "submit": "f11",
        "queue": [],
    }
    assert config["tui"]["keymap"]["editor"] == {"move_left": "f12"}


def test_permission_update_reports_profile_shadow_before_write(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    store.ensure()
    (tmp_path / "remote.config.toml").write_text(
        'sandbox_mode = "read-only"\n',
        encoding="utf-8",
    )
    session = ConfigSession(store, profile="remote")

    with pytest.raises(ConfigStoreError, match="shadowed"):
        session.update_user(
            {("sandbox_mode",): "workspace-write"},
            ensure_effective={("sandbox_mode",): "workspace-write"},
        )

    assert store.read_raw().get("sandbox_mode") != "workspace-write"


def test_permission_update_reports_cli_shadow_before_write(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    store.ensure()
    session = ConfigSession(
        store,
        (config_override(("sandbox_mode",), "read-only"),),
    )

    with pytest.raises(ConfigStoreError, match="shadowed"):
        session.update_user(
            {("sandbox_mode",): "workspace-write"},
            ensure_effective={("sandbox_mode",): "workspace-write"},
        )

    assert store.read_raw().get("sandbox_mode") != "workspace-write"


def test_retired_settings_are_reported_without_rewriting_user_config(tmp_path):
    store = ConfigStore(tmp_path / "config.toml")
    store.ensure()
    assert set(store.read_raw()["agents"]) == {"max_depth", "max_concurrent_threads_per_session"}
    old = """[agents]
max_depth = 2
default_fork_turns = 5
max_fork_context_chars = 40000
[mcp_servers.example]
command = "sample"
optional_startup_wait_sec = 0
"""
    store.path.write_text(old, encoding="utf-8")
    resolution = ConfigResolver(store).resolve()
    assert resolution.config["agents"] == {"max_depth": 2, "max_concurrent_threads_per_session": 4}
    assert resolution.config["mcp_servers"]["example"] == {"command": "sample"}
    assert len(resolution.startup_warnings) == 3
    assert store.path.read_text(encoding="utf-8") == old
