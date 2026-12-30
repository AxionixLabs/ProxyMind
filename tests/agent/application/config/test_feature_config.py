import pytest
from unittest.mock import Mock

from main import create_workspace_coding
from infrastructure.mcp.local_tool_factory import build_client_tool_registry
from infrastructure.config.schema import (
    ConfigValidationError,
    normalize_config,
    parse_config_override,
)
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore
from infrastructure.platform.images import FileImageReader
from agent.application.config.settings import FeatureSettings
from agent.ports.desktop import DesktopExecutionPort
from agent.ports.javascript import JavaScriptExecutionPort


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


@pytest.mark.parametrize("settings", [FeatureSettings(), FeatureSettings(
    subagents=True, request_permissions_tool=True, exec_permission_approvals=True,
)])
def test_registry_exposes_only_host_extensions_and_javascript_dependencies(tmp_path, settings) -> None:
    desktop = Mock(spec=DesktopExecutionPort)
    tools = build_client_tool_registry(
        create_workspace_coding(root=tmp_path, application_layout=None),
        javascript=Mock(spec=JavaScriptExecutionPort, can_start=True),
        desktop=desktop, image_reader=FileImageReader(tmp_path), features=settings,
    ).list_tools().tools
    assert {tool.name for tool in tools} == {
        "computer", "cua_repl_js", "cua_repl_js_reset", "exec_command", "shell_command", "write_stdin", "view_image",
    }
    description = next(tool.description for tool in tools if tool.name == "cua_repl_js")
    assert description
    for symbol in ("nodeRepl.write", "nodeRepl.capabilities", "dynamicImport", "hostTool", "emitImage"):
        assert symbol in description
    assert "接口可用不代表已获授权" in description
    desktop.execute.assert_not_called()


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


@pytest.mark.parametrize("computer", [True, False])
def test_js_repl_feature_removes_both_repl_tools_and_desktop(tmp_path, computer) -> None:
    tools = build_client_tool_registry(
        create_workspace_coding(root=tmp_path, application_layout=None),
        javascript=Mock(spec=JavaScriptExecutionPort, can_start=True),
        image_reader=FileImageReader(tmp_path),
        features=FeatureSettings(js_repl=False, computer=computer),
    ).list_tools().tools
    names = {tool.name for tool in tools}

    assert "cua_repl_js" not in names
    assert "cua_repl_js_reset" not in names
    assert not names


def test_permission_features_control_tool_surface(tmp_path) -> None:
    tools = build_client_tool_registry(
        create_workspace_coding(root=tmp_path, application_layout=None),
        javascript=Mock(spec=JavaScriptExecutionPort, can_start=True),
        image_reader=FileImageReader(tmp_path),
        features=FeatureSettings(
            computer=False,
            request_permissions_tool=False,
            exec_permission_approvals=False,
        ),
    ).list_tools().tools
    by_name = {tool.name: tool for tool in tools}

    assert "request_permissions" not in by_name
    assert "with_additional_permissions" not in by_name["shell_command"].inputSchema[
        "properties"
    ]["sandbox_permissions"]["enum"]
    assert "additional_permissions" not in by_name["exec_command"].inputSchema[
        "properties"
    ]


def test_permission_features_are_disabled_by_default(tmp_path) -> None:
    names = {
        tool.name
        for tool in build_client_tool_registry(
            create_workspace_coding(root=tmp_path, application_layout=None),
            javascript=Mock(spec=JavaScriptExecutionPort, can_start=True),
            image_reader=FileImageReader(tmp_path),
            features=FeatureSettings(computer=False),
        ).list_tools().tools
    }
    assert "request_permissions" not in names


def test_permission_features_can_be_enabled_explicitly(tmp_path) -> None:
    tools = build_client_tool_registry(
        create_workspace_coding(root=tmp_path, application_layout=None),
        javascript=Mock(spec=JavaScriptExecutionPort, can_start=True),
        image_reader=FileImageReader(tmp_path),
        features=FeatureSettings(
            computer=False,
            request_permissions_tool=True,
            exec_permission_approvals=True,
        ),
    ).list_tools().tools
    by_name = {tool.name: tool for tool in tools}

    assert "request_permissions" not in by_name
    assert "with_additional_permissions" in by_name["shell_command"].inputSchema[
        "properties"
    ]["sandbox_permissions"]["enum"]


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
