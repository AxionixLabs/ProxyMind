# -*- coding: utf-8 -*-

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from frontends.cli import doctor
from frontends.cli.commands import DoctorCommand
from frontends.cli.doctor import (
    DoctorCheck,
    DoctorContext,
    DoctorReport,
    diagnose,
)
from infrastructure.services.runtime_setup import resolve_service_runtime
from infrastructure.config.paths import ApplicationLayout
from infrastructure.hooks.discovery import HOOKS_FILE_NAME
from infrastructure.config.store import ConfigStore
from infrastructure.config.layers import PROJECT_CONFIG_DIR


def _doctor_context(tmp_path, *, packaged: bool = False) -> DoctorContext:
    config_home = tmp_path / "config"
    state_home = tmp_path / "state"
    runtime_spec = resolve_service_runtime(
        cache_root=tmp_path / "runtimes",
        platform="win32",
        level="INFO",
        packaged=packaged,
        application_root=str(tmp_path),
    )
    return DoctorContext(
        platform="win32",
        entry_mode="source",
        entry_root=tmp_path,
        state_home=state_home,
        config_path=config_home / "config.toml",
        packaged=packaged,
        runtime_spec=runtime_spec,
    )


def test_search_check_distinguishes_system_and_on_demand(monkeypatch, tmp_path) -> None:
    context = _doctor_context(tmp_path)
    monkeypatch.setattr(doctor.shutil, "which", lambda _command: None)
    monkeypatch.setattr(doctor, "installer_available", lambda _path: False)
    missing = doctor._search_check(context)
    assert missing.status == "warn" and missing.summary == "not found"
    monkeypatch.setattr(doctor, "installer_available", lambda _path: True)
    managed = doctor._search_check(context)
    assert managed.summary == "Zyra checks ripgrep on startup"
    assert managed.status == "warn"
    monkeypatch.setattr(doctor.shutil, "which", lambda _command: str(tmp_path / "rg"))
    system = doctor._search_check(context)
    assert system.status == "pass" and system.summary == "system"


def test_packaged_doctor_checks_installer_without_launching_it(monkeypatch, tmp_path) -> None:
    context = _doctor_context(tmp_path, packaged=True)
    missing = tmp_path / "zyra.exe"
    monkeypatch.setattr(doctor, "installer_path", lambda _root: missing)
    assert doctor._entry_layout_check(context).status == "fail"
    missing.write_bytes(b"fixture")
    missing.chmod(0o755)
    assert doctor._entry_layout_check(context).status == "pass"
    assert not context.state_home.exists()


def test_doctor_does_not_create_missing_state_home(tmp_path) -> None:
    context = _doctor_context(tmp_path)

    report = diagnose(context)

    assert report.exit_code == 0
    assert not context.state_home.exists()
    checks = {check.key: check for check in report.checks}
    assert {key for key in checks if key.startswith("tool.")} == {"tool.rg"}
    assert checks["state_home"].status == "warn"
    assert checks["config"].status == "warn"
    assert checks["external_mcp"].status == "warn"


def test_doctor_fails_for_invalid_mcp_config(tmp_path) -> None:
    context = _doctor_context(tmp_path)
    context.config_path.parent.mkdir()
    context.config_path.write_text(
        "[mcp_servers.remote]\nenabled = true\n",
        encoding="utf-8",
    )

    report = diagnose(context)

    checks = {check.key: check for check in report.checks}
    assert report.exit_code == 1
    assert checks["external_mcp"].status == "fail"
    assert "invalid" in checks["external_mcp"].summary


def test_doctor_reports_linked_worktree_trust_root(
    monkeypatch,
    tmp_path,
) -> None:
    context = _doctor_context(tmp_path)
    repository_root = tmp_path / "repository"
    git_dir = repository_root / ".git" / "worktrees" / "feature"
    git_dir.mkdir(parents=True)
    worktree_root = tmp_path / "worktree"
    worktree_root.mkdir()
    (worktree_root / ".git").write_text(
        f"gitdir: {git_dir}\n",
        encoding="utf-8",
    )
    ConfigStore(context.config_path).update({
        ("projects", str(repository_root)): {"trust_level": "trusted"},
    })
    monkeypatch.chdir(worktree_root)

    check = doctor._config_check(context)

    assert f"project={worktree_root.resolve()}" in check.detail
    assert f"trust={repository_root.resolve()}" in check.detail
    assert "trust_level=trusted" in check.detail


def test_doctor_reports_disabled_project_config_layer(
    monkeypatch,
    tmp_path,
) -> None:
    context = _doctor_context(tmp_path)
    project_root = tmp_path / "project"
    project_root.mkdir()
    (project_root / ".git").mkdir()
    project_config = project_root / PROJECT_CONFIG_DIR / "config.toml"
    project_config.parent.mkdir()
    project_config.write_text("[agents]\nmax_depth = 2\n", encoding="utf-8")
    ConfigStore(context.config_path).ensure()
    monkeypatch.chdir(project_root)

    check = doctor._config_check(context)

    assert "layers=user > project(disabled)" in check.detail
    assert "trust_level=unknown" in check.detail
    assert "disabled_layers=1" in check.detail


@pytest.mark.parametrize("model, missing", [("", "model, base_url"), ("local-model", "base_url")])
def test_doctor_names_missing_model_settings(tmp_path, model, missing):
    context = _doctor_context(tmp_path)
    ConfigStore(context.config_path).update({
        ("model_provider",): "custom",
        ("model",): model,
        ("model_providers", "custom", "name"): "Custom",
    })
    check = doctor._config_check(context)
    assert check.status == "warn"
    assert check.summary == "missing " + missing.replace("base_url", "model_providers.custom.base_url")
    assert str(context.config_path) in check.detail


def test_doctor_identifies_retired_settings_without_blame_on_project(tmp_path) -> None:
    context = _doctor_context(tmp_path)
    context.config_path.parent.mkdir()
    context.config_path.write_text(
        'model_provider = "local"\nmodel = "sample"\n[model_providers.local]\n'
        'base_url = "http://127.0.0.1:9"\nexperimental_bearer_token = "credential-sentinel"\n'
        '[agents]\ndefault_fork_turns = 5\nmax_fork_context_chars = 40000\n',
        encoding="utf-8",
    )
    check = doctor._config_check(context)
    assert check.status == "warn" and "config_warnings=2" in check.detail
    assert "agents.default_fork_turns" in check.summary
    assert "agents.max_fork_context_chars" in check.summary
    assert "project config" not in check.summary
    assert "credential-sentinel" not in check.summary + check.detail


def test_doctor_does_not_report_hook_warning_as_project_config_issue(
    monkeypatch,
    tmp_path,
) -> None:
    context = _doctor_context(tmp_path)
    ConfigStore(context.config_path).update({
        ("model_provider",): "openai-main",
        ("model",): "test-model",
        ("model_providers", "openai-main", "base_url"): "http://127.0.0.1:1234/v1",
    })
    (context.config_path.parent / HOOKS_FILE_NAME).write_text(
        "{broken",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    check = doctor._config_check(context)

    assert check.status == "pass"
    assert "ignored user-level settings" not in check.summary
    assert "config_warnings=" not in check.detail


def test_doctor_entry_skips_runtime_bootstrap(monkeypatch, tmp_path) -> None:
    emitted = []
    frontend = SimpleNamespace(
        application=SimpleNamespace(emit=emitted.append),
    )
    runtime_spec = resolve_service_runtime(
        cache_root=tmp_path / "runtimes",
        platform="win32",
        level="INFO",
        packaged=False,
        application_root=str(tmp_path),
    )
    report = DoctorReport(checks=(
        DoctorCheck("platform", "Platform", "pass", "win32 is supported"),
    ))
    diagnose_mock = Mock(return_value=report)
    app_layout = ApplicationLayout(
        mode="source",
        platform="win32",
        executable=tmp_path / "main.py",
        root=tmp_path,

    )

    monkeypatch.setattr(doctor, "resolve_cli_frontend", lambda _mode: frontend)
    monkeypatch.setattr(doctor, "resolve_application_layout", lambda **_kwargs: app_layout)
    monkeypatch.setattr(doctor, "resolve_service_runtime", lambda **_kwargs: runtime_spec)
    monkeypatch.setattr(doctor, "diagnose", diagnose_mock)
    monkeypatch.setattr(doctor, "state_home", lambda: tmp_path / "state")
    monkeypatch.setattr(
        doctor,
        "application_config_path",
        lambda: tmp_path / "config.toml",
    )
    result = doctor.run_doctor_command(
        DoctorCommand(),
        entry_file=str(tmp_path / "main.py"),
    )

    assert result == 0
    assert len(emitted) == 1
    assert emitted[0].type == "doctor"
    diagnose_mock.assert_called_once()
