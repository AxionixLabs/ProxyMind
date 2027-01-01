import hashlib
import json
import sys
from pathlib import Path

from infrastructure.update.zyra import native_target


def sky_receipt(tmp_path: Path, *, protocol: int = 1, worker_protocol: int = 1,
                extra_worker_field: bool = False, standalone: bool = True,
                authorization: str | None = "host-v1", browser_launch: str | None = None) -> dict[str, str]:
    """生成与发行布局相同的最小 Sky 清单、文件和回执。"""
    target = native_target()
    platform, arch = target.split("-")
    node = "bin/node.exe" if sys.platform == "win32" else "bin/node"
    entry = "bin/node_modules/@eidos/cua-repl/index.js"
    worker = "bin/node_modules/@eidos/repl/worker.js"
    files = {node: b"node", entry: b"entry", worker: b"worker"}
    api = {"protocol": worker_protocol, "worker": worker}
    if extra_worker_field:
        api["extra"] = "unexpected"
    manifest = json.dumps({
        "protocol": protocol, "version": "0.1.0", "platform": platform, "arch": arch,
        "node_modules": "bin/node_modules", "node_path": node, "mcp_entry": entry,
        "node_repl": api, "primary_desktop": True, "computer_runtime": 1,
        **({"browser": {"launch": browser_launch}} if browser_launch else {}),
        **({"sky_mcp": {
            "protocol": 1, "computer": "pixels-v1", "browser": "tabs-v2", "turn": "device-v1", "tools": ["js", "js_reset"],
            **({"authorization": authorization} if authorization is not None else {}),
            "profiles": {
                "standalone": {"entry": entry, "driver": 1},
                "scoped": {"entry": entry, "main_session": True},
            },
        }} if standalone else {}),
        "files": {path: hashlib.sha256(data).hexdigest() for path, data in files.items()},
    }).encode()
    digest = hashlib.sha256(manifest).hexdigest()
    root = tmp_path / "runtimes" / "cua_node" / digest[:16]
    for path, data in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(data)
    (root / node).chmod(0o700)
    (root / "manifest.json").write_bytes(manifest)
    return {
        "component": "sky", "target": target, "version": "0.1.0",
        "root": str(root), "node": str(root / node), "entry": str(root / entry),
        "manifestSha256": digest,
    }
