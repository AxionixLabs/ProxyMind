# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from backend.compile import build_command
from backend.routers import register_routers
from backend.utilities import const
from backend.utilities.paths import resource_path


@pytest.mark.parametrize(
    ("home", "storage", "expected"),
    [
        ("", "", ".helix"),
        ("custom-home", "", "custom-home"),
        ("", "data", "data"),
        ("custom-home", "data", "data"),
    ],
)
def test_service_writes_outside_host_roots(
    tmp_path: Path, home: str, storage: str, expected: str,
) -> None:
    environment = {
        **os.environ,
        "HOME": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "MIND_HOME": str(tmp_path / "config"),
        "MIND_STATE_HOME": str(tmp_path / "state"),
        "HELIX_HOME": str(tmp_path / home) if home else "",
        "HELIX_STORAGE_ROOT": str(tmp_path / storage) if storage else "",
    }
    subprocess.run(
        [
            sys.executable, "-c",
            "from loguru import logger\n"
            "from backend.utilities.runtime.pipeline import Active\n"
            "from backend.utilities.storage.output import mk_out_dir\n"
            "Active.active('INFO')\n"
            "logger.info('service started')\n"
            "output = mk_out_dir('', 'engine', 'tool')\n"
            "(output / 'result.txt').write_text('ok', encoding='utf-8')",
        ],
        cwd=Path(__file__).resolve().parents[2],
        env=environment,
        check=True,
    )
    root = tmp_path / expected / "storage"
    assert "service started" in (root / "helix.log").read_text(encoding="utf-8")
    result, = root.glob("outputs/engine/tool/*/result.txt")
    assert result.read_text(encoding="utf-8") == "ok"
    assert not list(tmp_path.rglob(".write_probe_*"))
    for directory in {".mind", "config", "state", ".helix", "custom-home"} - {expected}:
        assert not (tmp_path / directory).exists()


def test_web_display_name_is_independent_of_service_identity() -> None:
    app = FastAPI()
    register_routers(app)
    app.mount("/static", StaticFiles(directory=resource_path("web", "static")))
    with patch.object(const, "APP_DESC", "North & South"), TestClient(app) as client:
        for route in ("/", "/idle", "/logs"):
            page = client.get(route)
            assert page.status_code == 200
            assert "North &amp; South" in page.text
            assert "__APP_" not in page.text
        manifest = client.get("/static/site.webmanifest").json()
        assert manifest["name"] == manifest["short_name"] == "North & South"
        assert client.get("/healthz").json()["service"] == "helix mcp"


def test_package_display_name_preserves_entry_and_bundle_identity() -> None:
    with patch.object(const, "APP_DESC", "North & South"):
        windows = build_command("win32")
        macos = build_command("darwin")
    assert "--product-name=North & South" in windows
    assert "--macos-app-name=North & South" in macos
    assert "--macos-signed-app-name=Helix" in macos
    assert windows[-1] == macos[-1] == "backend/service.py"
    root = Path(__file__).resolve().parents[2]
    assert (root / windows[-1]).is_file()
    for command, option in (
        (windows, "--windows-icon-from-ico="),
        (macos, "--macos-app-icon="),
    ):
        assert "--output-filename=helix" in command
        assert "--output-folder-name=helix" in command
        icon, = (arg.removeprefix(option) for arg in command if arg.startswith(option))
        assert (root / icon).is_file()


def test_module_command_displays_service_help(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-m", "backend.service", "--help"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(root), "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    assert const.APP_DESC in result.stdout
    assert "python -m backend.service" in result.stdout
    assert "--level" in result.stdout
