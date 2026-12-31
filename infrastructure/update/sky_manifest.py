# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""制包与宿主启动共用的 Sky MCP 契约，完整发行验签由 Zyra 负责。"""

import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from infrastructure.update.zyra import (
    MAX_METADATA,
    Receipt,
    is_link_or_reparse_point,
    parse_metadata,
)

NODE = "bin/node.exe" if sys.platform == "win32" else "bin/node"
MODULES = "bin/node_modules"
ENTRY = f"{MODULES}/@eidos/cua-repl/index.js"
WORKER = f"{MODULES}/@eidos/repl/worker.js"
MAX_WORKER_BYTES = 64 << 20


class MissingStandaloneMcp(ValueError):
    """旧版运行库不能通过独立 MCP 连接向宿主逐步申请授权。"""


@dataclass(frozen=True, slots=True)
class SkyManifest:
    """从同一份已核验清单取得版本、完整摘要和独立启动能力。"""

    version: str
    sha256: str
    isolated_browser: bool


def verify_sky_manifest(root: Path, target: str, *, receipt: Receipt | None = None) -> SkyManifest:
    """只接受固定的本机入口和协议，按清单核对服务和工作进程。"""
    path = root / "manifest.json"
    if not path.is_file() or is_link_or_reparse_point(path):
        raise ValueError("Invalid Sky manifest path")
    with path.open("rb") as stream:
        raw = stream.read(MAX_METADATA + 1)
    manifest = parse_metadata(raw)
    api = manifest.get("node_repl")
    mcp = manifest.get("standalone_mcp")
    files = manifest.get("files")
    version = manifest.get("version")
    if (
        type(manifest.get("protocol")) is not int or manifest["protocol"] != 1
        or not isinstance(api, dict) or type(api.get("protocol")) is not int
        or api != {"protocol": 1, "worker": WORKER}
        or not isinstance(version, str) or not version
        or f"{manifest.get('platform')}-{manifest.get('arch')}" != target
        or manifest.get("node_path") != NODE or manifest.get("node_modules") != MODULES
        or manifest.get("mcp_entry") != ENTRY or not isinstance(files, dict)
    ):
        raise ValueError("Expected Sky Node REPL protocol 1")
    sha256 = hashlib.sha256(raw).hexdigest()
    if receipt is not None and (version != receipt.version or sha256 != receipt.manifestSha256):
        raise ValueError("Sky manifest does not match the installation receipt")
    for member in (NODE, ENTRY, WORKER):
        file = root / member
        digest = files.get(member)
        if (
            not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not file.is_file() or is_link_or_reparse_point(file) or not file.stat().st_size
        ):
            raise ValueError("Invalid Sky runtime member")
    if (root / WORKER).stat().st_size > MAX_WORKER_BYTES:
        raise ValueError("Oversized Sky worker")
    for member in (ENTRY, WORKER):
        with (root / member).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != files[member]:
                raise ValueError("Sky worker or MCP entry integrity check failed: invalid digest")
    if "standalone_mcp" not in manifest:
        raise MissingStandaloneMcp("Sky manifest is missing standalone_mcp")
    if not isinstance(mcp, dict) or type(mcp.get("protocol")) is not int or type(mcp.get("driver")) is not int:
        raise ValueError("Expected Sky standalone_mcp protocol 1")
    if mcp == {"protocol": 1, "driver": 1}:
        raise MissingStandaloneMcp("Sky standalone_mcp is missing host-v1 authorization")
    if mcp != {"protocol": 1, "driver": 1, "authorization": "host-v1"}:
        raise ValueError("Expected Sky standalone_mcp protocol 1 with host-v1 authorization")
    browser = manifest.get("browser")
    return SkyManifest(
        version, sha256,
        isolated_browser=isinstance(browser, dict) and browser.get("launch") == "isolated",
    )


if __name__ == '__main__':
    pass
