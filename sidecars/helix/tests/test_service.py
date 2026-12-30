# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jwt
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from mcp.server.fastmcp import FastMCP

from sidecars.helix import service
from sidecars.helix.compile import build_command
from sidecars.helix.mcp_hub.hub_manage import DeviceManage
from sidecars.helix.middlewares.mid_auth import (
    ServiceTokenVerifier,
    derive_hs256_secret,
)
from sidecars.helix.register import register_all_tools
from sidecars.helix.routers import register_routers
from sidecars.helix.utilities import const
from sidecars.helix.utilities.paths import resource_path
from sidecars.helix.utilities.runtime import (
    Idle,
    app_ctx,
)
from sidecars.helix.utilities.runtime.exec_env import exec_env
from tests.fixtures import public_identifiers as published


@pytest.mark.anyio
async def test_service_starts_without_external_utilities_and_checks_adb_only_on_use() -> None:
    server = FastMCP("test")
    devices = DeviceManage()
    original = os.environ.get("PATH")
    with patch("shutil.which", return_value=None) as which:
        register_all_tools(server, devices, Idle(ttl_sec=60), app_ctx)
        assert os.environ.get("PATH") == original
        names = {tool.name for tool in await server.list_tools()}
        assert "sleep" in names
        assert not names.intersection({"adb", "ffmpeg", "ffprobe", "k6", "runtime_capabilities", "heal_element"})
        assert set(exec_env()["tools"]) == {"framix", "memrix"}
        assert all(call.args[0] != "adb" for call in which.call_args_list)
        with pytest.raises(RuntimeError, match="Android SDK Platform-Tools"):
            await devices.connect()
        which.assert_called_with("adb")


@pytest.mark.anyio
async def test_service_verifies_client_identity_and_rejects_untrusted_claims() -> None:
    assert const.RS_URL == "http://127.0.0.1:3333/tools/mcp"
    now = int(time.time())
    master = b"test-host-credential"
    key = derive_hs256_secret(master, ts=now)
    verifier = ServiceTokenVerifier(master)
    claims = {
        "iss": "https://auth.tools.local/issuer",
        "aud": "tool-service-mcp",
        "exp": now + 120,
        "scope": "user",
    }
    access = await verifier.verify_token(jwt.encode(claims, key, algorithm="HS256"))
    assert access is not None
    assert access.client_id == "agent-client"
    assert access.scopes == ["user"]
    other = derive_hs256_secret(b"wrong-credential", ts=now)
    assert await verifier.verify_token(jwt.encode(claims, other, algorithm="HS256")) is None
    for field in ("iss", "aud"):
        invalid = jwt.encode({**claims, field: "untrusted"}, key, algorithm="HS256")
        assert await verifier.verify_token(invalid) is None


@pytest.mark.parametrize("key", [None, " ", "test-host-credential"])
def test_start_requires_and_consumes_host_credential(key: str | None) -> None:
    environment = {"HELIX_HOME": "data"}
    if key is not None:
        environment["HELIX_MCP_AUTH_KEY"] = key

    def start(level: str, secret: bytes) -> None:
        assert environment == {"HELIX_HOME": "data"}
        assert level == "INFO"
        assert secret == b"test-host-credential"

    with (
        patch.object(service, "os", SimpleNamespace(environ=environment)),
        patch.object(service.ServiceCommandLine, "parse_args", return_value=SimpleNamespace(level="INFO")),
        patch.object(service, "run_service", side_effect=start) as run,
    ):
        if key and key.strip():
            service.main()
            run.assert_called_once()
        else:
            with pytest.raises(SystemExit, match="from the client"):
                service.main()
            run.assert_not_called()
    assert environment == {"HELIX_HOME": "data"}
    assert not hasattr(const, "MASTER")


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
        published.CONFIG_HOME_ENV: str(tmp_path / "config"),
        published.STATE_HOME_ENV: str(tmp_path / "state"),
        "HELIX_HOME": str(tmp_path / home) if home else "",
        "HELIX_STORAGE_ROOT": str(tmp_path / storage) if storage else "",
    }
    subprocess.run(
        [
            sys.executable, "-c",
            "from loguru import logger\n"
            "from sidecars.helix.utilities.runtime.pipeline import Active\n"
            "from sidecars.helix.utilities.storage.output import mk_out_dir\n"
            "Active.active('INFO')\n"
            "logger.info('service started')\n"
            "output = mk_out_dir('', 'engine', 'tool')\n"
            "(output / 'result.txt').write_text('ok', encoding='utf-8')",
        ],
        cwd=Path(__file__).resolve().parents[3],
        env=environment,
        check=True,
    )
    root = tmp_path / expected / "storage"
    assert "service started" in (root / "service.log").read_text(encoding="utf-8")
    result, = root.glob("outputs/engine/tool/*/result.txt")
    assert result.read_text(encoding="utf-8") == "ok"
    assert not list(tmp_path.rglob(".write_probe_*"))
    for directory in {published.DEFAULT_HOME, "config", "state", ".helix", "custom-home"} - {expected}:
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
        assert client.get("/healthz").json()["service"] == "tool-service"


def test_package_display_name_preserves_entry_and_bundle_identity() -> None:
    with patch.object(const, "APP_DESC", "North & South"):
        windows = build_command("win32", Path("output"))
        macos = build_command("darwin", Path("output"))
    assert "--product-name=North & South" in windows
    assert "--macos-app-name=North & South" in macos
    assert "--macos-signed-app-name=Helix" in macos
    assert windows[-1] == macos[-1] == "sidecars/helix/service.py"
    for command in (windows, macos):
        assert "--include-data-dir=sidecars/helix/web=web" in command
        assert all("requires" not in argument for argument in command)
    root = Path(__file__).resolve().parents[3]
    assert (root / windows[-1]).is_file()
    for command, option in (
        (windows, "--windows-icon-from-ico="),
        (macos, "--macos-app-icon="),
    ):
        assert "--output-filename=helix" in command
        assert "--output-folder-name=helix" in command
        assert "--include-data-dir=sidecars/helix/web=web" in command
        icon, = (arg.removeprefix(option) for arg in command if arg.startswith(option))
        assert (root / icon).is_file()


def test_module_command_displays_service_help(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run(
        [sys.executable, "-m", "sidecars.helix.service", "--help"],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(root), "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=True,
    )
    assert const.APP_DESC in result.stdout
    assert "python -m sidecars.helix.service" in result.stdout
    assert "--level" in result.stdout
