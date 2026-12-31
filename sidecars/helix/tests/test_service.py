# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import hmac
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
from mcp import types as mcp_types
from mcp.server.fastmcp import FastMCP

from sidecars.helix import service
from sidecars.helix.compile import build_command
from sidecars.helix.mcp_hub.hub_manage import DeviceManage
from sidecars.helix.middlewares.mid_auth import (
    ServiceTokenVerifier,
    derive_hs256_secret,
)
from sidecars.helix.register import (
    ProfiledMCP,
    register_all_tools,
)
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


def _token(master: bytes, profile: str = "app", **updates) -> str:
    now = int(time.time())
    issued = now - 1200
    claims = {
        "iss": "https://auth.tools.local/issuer",
        "aud": "tool-service-mcp",
        "sub": "local-user",
        "iat": issued,
        "exp": now + 120,
        "scope": "profiled",
        "profile": profile,
        "jti": "session",
        **updates,
    }
    return jwt.encode(
        claims, derive_hs256_secret(master, ts=issued),
        algorithm="HS256", headers={"kid": str(issued // 300)},
    )


@pytest.mark.anyio
async def test_service_verifies_client_identity_and_rejects_untrusted_claims() -> None:
    assert const.RS_URL == "http://127.0.0.1:3333/tools/mcp"
    master = b"test-host-credential"
    verifier = ServiceTokenVerifier(master)
    access = await verifier.verify_token(_token(master))
    assert access is not None
    assert access.client_id == "agent-client"
    assert access.scopes == ["profiled"]
    assert access.subject == "local-user:app:session"
    assert await verifier.verify_token(_token(b"wrong-credential")) is None
    assert await verifier.verify_token("malformed") is None
    now = int(time.time())
    for update in (
        {"iss": "untrusted"}, {"aud": "untrusted"}, {"sub": "untrusted"}, {"jti": ""},
        {"scope": "user"}, {"profile": "admin"}, {"iat": now - 9000},
        {"exp": now - 1}, {"exp": now + 3601},
    ):
        assert await verifier.verify_token(_token(master, **update)) is None


@pytest.mark.anyio
async def test_real_catalog_exposes_only_expected_common_tools_and_expires() -> None:
    master = b"test-host-credential"
    verifier = ServiceTokenVerifier(master)
    server = ProfiledMCP("test")
    register_all_tools(server, DeviceManage(), Idle(ttl_sec=60), app_ctx)
    assert await server.list_tools() == []
    catalogs = {}
    for profile in ("app", "api"):
        access = await verifier.verify_token(_token(master, profile))
        assert access is not None
        with patch("sidecars.helix.register.get_access_token", return_value=access):
            catalogs[profile] = {tool.name for tool in await server.list_tools()}
            access.expires_at = int(time.time()) - 1
            assert await server.list_tools() == []
    assert catalogs["app"] & catalogs["api"] == {"sleep", "query_idle"}
    assert {"screenshot", "mx_sample_mem", "fx_frame_analysis", "audio_play", "scrcpy_mirror"} <= catalogs["app"]
    assert {"nexus_http_request", "security_digest"} <= catalogs["api"]


def test_mcp_scopes_bind_discovery_execution_and_session_ownership() -> None:
    master = b"test-host-credential"
    calls = []

    def register(server: FastMCP, *_args) -> None:
        def example() -> str:
            calls.append("called")
            return "ok"

        for name, domain, group in (
            ("device", "device", "ui"), ("net", "bench", "nexus"),
            ("common", "common", "inspect"), ("hidden", "common", "inspect"),
            ("unknown", "bench", "new"),
        ):
            server.add_tool(example, name=name, meta={"domain": domain, "class": group, "hidden": name == "hidden"})

    with (
        patch("uvicorn.run") as run,
        patch("sidecars.helix.utilities.runtime.Active.active"),
        patch("sidecars.helix.register.register_all_tools", side_effect=register),
    ):
        service.run_service("INFO", master)
    version = mcp_types.LATEST_PROTOCOL_VERSION
    init = {
        "jsonrpc": "2.0", "method": "initialize", "id": 1,
        "params": {"protocolVersion": version, "clientInfo": {"name": "client", "version": "1"}, "capabilities": {}},
    }
    endpoint = "/tools/mcp"
    with TestClient(run.call_args.args[0], base_url="http://127.0.0.1:3333") as client:
        client.headers["accept"] = "application/json, text/event-stream"
        assert client.post(endpoint, json=init).status_code == 401
        for profile, names, denied in (
            ("app", {"common", "device"}, "net"),
            ("api", {"common", "net"}, "device"),
            ("probe", set(), "common"),
        ):
            headers = {"authorization": f"Bearer {_token(master, profile)}"}
            response = client.post(endpoint, headers=headers, json=init)
            assert response.status_code == 200
            headers["mcp-session-id"] = response.headers["mcp-session-id"]
            headers["mcp-protocol-version"] = version
            ready = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            assert client.post(endpoint, headers=headers, json=ready).status_code == 202
            listing = {"jsonrpc": "2.0", "method": "tools/list", "id": 2}
            tools = client.post(endpoint, headers=headers, json=listing).json()["result"]["tools"]
            assert {tool["name"] for tool in tools} == names
            another = {**headers, "authorization": f"Bearer {_token(master, 'api', jti='other')}"}
            assert client.post(endpoint, headers=another, json=listing).status_code == 404
            invoke = {"jsonrpc": "2.0", "method": "tools/call", "id": 3, "params": {"name": denied}}
            error = client.post(endpoint, headers=headers, json=invoke).json()["result"]
            assert error["isError"] and "unavailable" in error["content"][0]["text"]
            if names:
                invoke["params"] = {"name": "common"}
                result = client.post(endpoint, headers=headers, json=invoke).json()["result"]
                assert not result["isError"]
            assert client.delete(endpoint, headers=headers).is_success
        assert calls == ["called", "called"]


def test_lifecycle_signature_is_bound_to_the_current_service_and_separate_from_mcp_tokens() -> None:
    master = b"test-host-credential"
    with (
        patch("uvicorn.run") as run,
        patch("sidecars.helix.utilities.runtime.Active.active"),
        patch("sidecars.helix.register.register_all_tools"),
    ):
        service.run_service("INFO", master)
    with TestClient(run.call_args.args[0]) as client, patch("sidecars.helix.routers.rt_basic._request_exit") as exit_service:
        challenge = "c" * 32
        identity = client.get("/healthz", params={"challenge": challenge}).json()
        instance = identity["instance"]
        message = f"health:{instance}:{challenge}".encode()
        assert identity["proof"] == hmac.digest(master, message, "sha256").hex()
        old = hmac.digest(master, b"shutdown:old-instance", "sha256").hex()
        for credential in (_token(master), _token(master, "probe"), old, identity["proof"]):
            response = client.post("/shutdown", headers={"authorization": f"Bearer {credential}"})
            assert response.status_code == 403
        exit_service.assert_not_awaited()
        current = hmac.digest(master, f"shutdown:{instance}".encode(), "sha256").hex()
        assert client.post("/shutdown", headers={"authorization": f"Bearer {current}"}).status_code == 202
        exit_service.assert_awaited_once_with()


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
        health = client.get("/healthz").json()
        assert health["service"] == "tool-service"
        assert health["mcp_profiles"] == ["app", "api"]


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
