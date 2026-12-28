# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from __future__ import annotations

import json
import os
import shutil
import sys
import typing
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

if typing.TYPE_CHECKING:
    from agent_runtime import (
        AgentRuntimeConfig,
        ReceiptStore,
    )
    from agent.protocol.json_value import ThawedJsonValue


@dataclass(frozen=True, slots=True)
class NativeRuntime:
    """定位本地内核和独立的持久化目录，不使用服务端执行地址。"""

    binary: Path
    home: Path

    @classmethod
    def discover(cls, root: Path, state: Path) -> NativeRuntime:
        """优先使用显式路径，其次使用安装包内核和开发环境程序。"""
        platform = {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")
        name = "eidos-server.exe" if sys.platform == "win32" else "eidos-server"
        bundled = root / "schematic" / "supports" / platform / name
        configured = os.environ.get("EIDOS_SERVER_BIN")
        if configured and not Path(configured).is_absolute():
            raise ValueError("EIDOS_SERVER_BIN 必须是绝对路径")
        binary = Path(configured) if configured else bundled
        if not configured and not bundled.is_file():
            binary = Path(shutil.which(name) or bundled)
        return cls(binary, Path(os.environ.get("EIDOS_HOME") or state / "kernel").expanduser().resolve())

    def configure(
        self,
        cwd: str,
        preferences: typing.Mapping[str, ThawedJsonValue],
        receipts: ReceiptStore,
        *,
        management: bool = False,
    ) -> AgentRuntimeConfig:
        """按轮冻结模型配置，模型密钥仅通过子进程环境传递。"""
        from agent_runtime import AgentRuntimeConfig

        if not self.binary.is_file():
            raise FileNotFoundError(f"缺少本地执行内核 {self.binary}，请设置 EIDOS_SERVER_BIN")
        env = {
            key: value for key, value in os.environ.items()
            if key.upper() in {
                "HOME", "USER", "PATH", "TMP", "TEMP", "TMPDIR", "LANG", "LC_ALL",
                "SHELL", "USERPROFILE", "SYSTEMROOT", "LOCALAPPDATA", "APPDATA",
                "COMSPEC", "PATHEXT", "AGENT_CA_CERTIFICATE",
            }
        }
        # 不继承远程执行地址。内核用缺省值启用本地沙箱，显式 none 会连本地执行一起禁用。
        overrides = [
            "analytics.enabled=false", "check_for_update_on_startup=false", "feedback.enabled=false",
            "tools.update_plan.enabled=true",
        ]
        primary = preferences.get("primary")
        if isinstance(primary, dict) and primary.get("enabled"):
            model = str(primary.get("model") or "").strip()
            endpoint = str(primary.get("base_url") or "").strip()
            if model:
                overrides.append("model=" + json.dumps(model, ensure_ascii=False))
            if endpoint:
                url = urlsplit(endpoint)
                if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.query or url.fragment:
                    raise ValueError("请配置不含凭据的模型服务根地址")
                route = primary.get("route") or "responses"
                wire = {"responses": "responses", "chat_completions": "chat", "messages": "anthropic"}.get(str(route))
                if not wire:
                    raise ValueError(f"本地内核不支持此模型协议 {route}")
                prefix = "model_providers.host."
                overrides.extend((
                    'model_provider="host"',
                    prefix + 'name="Host"',
                    prefix + "base_url=" + json.dumps(endpoint.rstrip("/")),
                    prefix + "wire_api=" + json.dumps(wire),
                    prefix + "requires_openai_auth=false",
                ))
                if primary.get("apikey"):
                    env["AGENT_MODEL_KEY"] = str(primary["apikey"])
                    overrides.append(prefix + 'env_key="AGENT_MODEL_KEY"')
            elif primary.get("apikey"):
                raise ValueError("使用模型密钥时必须配置对应的模型服务地址")
            effort = primary.get("reasoning_effort")
            if effort in ("minimal", "low", "medium", "high", "xhigh"):
                overrides.append("model_reasoning_effort=" + json.dumps(effort))
        if not management and not any(item.startswith("model_provider=") for item in overrides):
            if not (self.home / "config.toml").is_file():
                raise ValueError(f"请先配置模型地址和模型名，或在 {self.home / 'config.toml'} 配置本地模型")
            if key := os.environ.get("AGENT_MODEL_KEY"):
                env["AGENT_MODEL_KEY"] = key
        return AgentRuntimeConfig(
            server_bin=str(self.binary), home=str(self.home), cwd=cwd,
            config_overrides=tuple(overrides), env=env, expected_version="0.1.0",
            required_capabilities=() if management else ("approvals", "userInput", "thread/tools/replace"),
            tool_capabilities=None if management else {"dynamicTools": True, "userInput": True, "approvals": True},
            receipts=receipts,
        )


if __name__ == '__main__':
    pass
