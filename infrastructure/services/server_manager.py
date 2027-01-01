# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import contextlib
import hmac
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from mcp import types as mcp_types

from infrastructure.errors import AppError
from infrastructure.services.runtime_context import ServiceRuntimeSpec
from infrastructure.services.tool_credentials import (
    issue_tool_token,
    signing_key,
)
from infrastructure.update.zyra import runtime_environment
from metadata import const
from observability import (
    observe,
    observe_exception,
)
from protocol.transport import config


class ServerManage(object):
    """管理本地后台服务的启动、探测、重启和关闭。"""

    def __init__(
        self,
        spec: ServiceRuntimeSpec,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
    ):
        """绑定工具服务运行时并初始化本地服务 HTTP 客户端。"""
        self._spec = spec
        self.env = dict(env or {})
        self.url = config.BASE_URL.rstrip("/")

        parsed = urlparse(self.url)
        self.port = int(parsed.port or 80)

        # Windows 回环端口关闭后，系统返回连接拒绝可能需要两秒左右。
        request_timeout = httpx.Timeout(0.6, connect=3.0) if timeout is None else timeout
        self._client = httpx.AsyncClient(
            base_url=self.url, timeout=request_timeout, trust_env=False
        )

        self._lifecycle_lock: asyncio.Lock = asyncio.Lock()

    async def verified_instance(self) -> str | None:
        """只信任能证明用户密钥归属的服务，拒绝旧版本和未知的端口占用者。"""
        challenge = secrets.token_hex(16)
        try:
            response = await self._client.get("/healthz", params={"challenge": challenge})
            response.raise_for_status()
            data = response.json()
        except httpx.ConnectError:
            return None
        except (httpx.HTTPError, ValueError):
            raise AppError(f"Cannot verify tool service on port {self.port}") from None

        if not (
            response.status_code == 200
            and isinstance(data, dict)
            and data.get("ok") is True
            and data.get("service") == config.MCP_SERVER_NAME
            and data.get("transport") == "streamable-http"
            and data.get("mcp_profiles") == ["app", "api"]
        ):
            raise AppError(f"Incompatible tool service on port {self.port}. Update or stop it first.")
        instance, proof = data.get("instance"), data.get("proof")
        if (
            not isinstance(instance, str) or not re.fullmatch("[0-9a-f]{32}", instance)
            or not isinstance(proof, str) or not proof.isascii()
        ):
            raise AppError(f"Missing tool service identity on port {self.port}")
        message = f"health:{instance}:{challenge}".encode("ascii")
        expected = hmac.digest(signing_key(), message, "sha256").hex()
        if not hmac.compare_digest(proof, expected):
            raise AppError(f"Untrusted tool service on port {self.port}")
        return instance

    async def probe_mcp_bootstrap(self) -> bool:
        """用仅限探测的短期身份验证 MCP 握手，不读取或调用工具。"""
        protocol_version = str(mcp_types.LATEST_PROTOCOL_VERSION)
        session_id = ""
        headers = {
            "accept": "application/json, text/event-stream",
            "content-type": "application/json",
            "authorization": f"Bearer {issue_tool_token('probe', ttl_sec=30)}",
        }
        initialize_payload = {
            "jsonrpc": "2.0",
            "id": "bootstrap-init",
            "method": "initialize",
            "params": {
                "protocolVersion": protocol_version,
                "capabilities": {},
                "clientInfo": {
                    "name": config.CLIENT_ID,
                    "version": const.APP_VERSION
                }
            }
        }
        try:
            init_resp = await self._client.request(
                "POST",
                config.MCP_ED,
                headers=headers,
                json=initialize_payload,
                timeout=3.0
            )
            if init_resp.status_code != 200:
                observe("mcp.probe.failed", level="WARNING", reason="status", status=init_resp.status_code)
                return False
            value = init_resp.headers.get("mcp-session-id", "")
            if not value or not all("!" <= char <= "~" for char in value):
                observe("mcp.probe.failed", level="WARNING", reason="missing_session")
                return False
            session_id = value
            try:
                payload = init_resp.json()
                if (
                    not isinstance(payload, dict)
                    or payload.get("jsonrpc") != "2.0"
                    or payload.get("id") != initialize_payload["id"]
                    or "error" in payload
                ):
                    return False
                result = mcp_types.InitializeResult.model_validate(payload.get("result"))
            except ValueError:
                observe("mcp.probe.failed", level="WARNING", reason="invalid_handshake")
                return False
            ok = (
                result.serverInfo.name == config.MCP_SERVER_NAME
                and result.protocolVersion == protocol_version
                and result.capabilities.tools is not None
            )
            observe("mcp.probe.complete", ok=ok, session=True)
            return ok

        except (httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout) as e:
            observe_exception("mcp.probe.failed", e, level="WARNING", reason="timeout")
            return False
        except httpx.ConnectError as e:
            observe_exception("mcp.probe.failed", e, level="WARNING", reason="connect")
            return False
        except httpx.RemoteProtocolError as e:
            observe_exception("mcp.probe.failed", e, level="WARNING", reason="protocol")
            return False
        except httpx.HTTPError as e:
            observe_exception("mcp.probe.failed", e, level="WARNING", reason="http")
            return False

        finally:
            if session_id:
                with contextlib.suppress(httpx.HTTPError):
                    await self._client.request(
                        "DELETE",
                        config.MCP_ED,
                        headers={
                            **headers,
                            "mcp-session-id": session_id,
                            "mcp-protocol-version": protocol_version,
                        },
                        timeout=1.5
                    )

    async def wait_until_ready(self, wait_sec: float, interval: float) -> bool:
        """在限定时间内轮询健康检查和 MCP 握手状态。"""
        deadline = time.monotonic() + max(0.5, wait_sec)
        while time.monotonic() < deadline:
            await asyncio.sleep(interval)

            if await self.verified_instance() is None:
                continue
            if not await self.probe_mcp_bootstrap():
                continue

            observe("server.ready", port=self.port)
            return True

        return False

    async def _stop_unlocked(self) -> None:
        """请已验证的实例自行退出，不向端口占用者发送系统信号。"""
        instance = await self.verified_instance()
        if instance is None:
            return
        message = f"shutdown:{instance}".encode("ascii")
        signature = hmac.digest(signing_key(), message, "sha256").hex()
        try:
            response = await self._client.post("/shutdown", headers={"authorization": f"Bearer {signature}"})
        except httpx.ConnectError:
            return
        except httpx.HTTPError:
            raise AppError("Tool service shutdown failed") from None
        if response.status_code != 202:
            raise AppError("Tool service refused shutdown")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            await asyncio.sleep(0.1)
            if await self.verified_instance() != instance:
                return
        raise AppError("Tool service shutdown timed out")

    async def stop(self) -> None:
        """串行请求当前用户共享的本地服务退出。"""
        async with self._lifecycle_lock:
            await self._stop_unlocked()

    async def restart(self) -> None:
        """串行重启本地后台服务。"""
        async with self._lifecycle_lock:
            observe("server.restart", port=self.port)
            await self._stop_unlocked()
            await self.spawn()

    async def ensure_running_unlocked(self, wait_sec: float = 10.0, interval: float = 0.3) -> None:
        """确保本地后台服务可用；调用方负责持有生命周期锁。"""
        if await self.verified_instance() is not None:
            if await self.probe_mcp_bootstrap():
                return
            raise AppError("Tool service refused the authenticated MCP handshake")

        await self.spawn()

        if await self.wait_until_ready(wait_sec, interval):
            return

        raise AppError("MCP not ready (bootstrap timeout)")

    async def ensure_running(self, wait_sec: float = 10.0, interval: float = 0.3) -> None:
        """串行确保本地后台服务可用。"""
        async with self._lifecycle_lock:
            await self.ensure_running_unlocked(wait_sec=wait_sec, interval=interval)

    async def spawn(self) -> None:
        """按配置命令启动本地后台服务进程。"""
        observe("server.spawn.start", port=self.port)

        cwd = self._spec.working_directory
        if not self._spec.packaged:
            source = Path(__file__).resolve().parents[2]
            if not cwd or not Path(cwd).is_absolute() or Path(cwd).resolve() != source:
                raise AppError("Expected a trusted tool service source directory")
            cwd = str(source)

        windows = sys.platform == "win32"
        command = self._spec.launch_command
        credential = signing_key().decode("ascii")
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env={**runtime_environment({**os.environ, **self.env}), "HELIX_MCP_AUTH_KEY": credential},
                cwd=cwd,
                creationflags=subprocess.CREATE_NO_WINDOW if windows else 0,
                start_new_session=not windows,
            )
        except Exception as e:
            observe_exception("server.spawn.failed", e, port=self.port, include_message=False)
            raise AppError("Could not start the local tool service. Check its installation.") from e

        observe("server.spawn.complete", port=self.port, pid=process.pid)

    async def close(self) -> None:
        """关闭本地服务管理器持有的 HTTP 客户端。"""
        await self._client.aclose()


if __name__ == '__main__':
    pass
