# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""原生客户端的依赖装配、发行包核验及显式发布。"""

import argparse
import base64
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import typing
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import urlopen

from pydantic import BaseModel

from build import (
    KernelManifest,
    kernel_assets,
    parse_kernel_manifest,
    verify_kernel_files,
)
from infrastructure.errors import AppError
from metadata import const

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "https://registry.npmjs.org"
LAUNCHER = "@craftline/mind"
PREVIEW = "http://127.0.0.1:48761"
WORKER = "lib/node_modules/@eidos/repl/worker.js"
TARGETS = {"win32": "win-x64", "darwin": "macos-arm64"}


class CatalogEntry(BaseModel):
    """固定下载地址和两层摘要。"""

    url: str
    version: str
    bytes: int
    sha256: str
    manifestSha256: str


class Catalog(BaseModel):
    """校验安装器实际嵌入的单平台清单。"""

    component: typing.Literal["sky"]
    target: str
    releases: tuple[CatalogEntry]


@dataclass(frozen=True)
class Runtime:
    """已经完成离线核验的安装器和下载对象。"""

    installer: Path
    archive: Path
    entry: CatalogEntry


def run(
    cwd: Path,
    *args: str,
    extra: dict[str, str] | None = None,
    capture: bool = False,
    authenticated: bool = False,
) -> str:
    """用参数数组运行构建步骤，限制发布凭据和旧安装器配置的继承。"""
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("SKY_R2_", "RUNTIME_R2_", "ZYRA_", "EIDOS_"))
        and (authenticated or key.upper() not in {"NODE_AUTH_TOKEN", "NPM_TOKEN"})
    }
    env.update(extra or {})
    program = shutil.which(args[0])
    if not program:
        raise AppError(f"Missing build program: {args[0]}")
    result = subprocess.run(
        [program, *args[1:]], cwd=cwd, env=env, check=True,
        stdout=subprocess.PIPE if capture else None,
    )
    return result.stdout.decode("utf-8").strip() if capture else ""


def digest(path: Path) -> str:
    """只读取普通文件。"""
    if path.is_symlink() or not path.is_file() or not path.stat().st_size:
        raise AppError(f"Missing release file: {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare_host(ops: str, source: Path, stage: Path) -> KernelManifest:
    """优先核验同级交付包，缺少清单时用上游原生工具制作单平台交付包。"""
    assets = kernel_assets(ops)
    dist = source / "dist"
    index = dist / "manifest.json"
    if source.is_symlink() or dist.is_symlink() or index.is_symlink():
        raise AppError("Redirected kernel distribution")
    if index.exists():
        bundle = parse_kernel_manifest(index.read_bytes())
        paths = [*assets, "sdk/" + bundle.wheel]
        verify_kernel_files(bundle, dist, {name: name for name in paths})
        return bundle

    if not (source / "tools/host_bundle.py").is_file():
        raise AppError(f"Expected host distribution or source checkout under {source}")
    revision = run(source, "git", "rev-parse", "HEAD", capture=True)
    run(source, "node", "tools/build-runtime.mjs", "server", "--release")
    run(source, sys.executable, "tools/host_bundle.py", "stage", TARGETS[ops], "--output", str(stage))
    sdk = stage / "sdk"
    run(source, sys.executable, "-m", "pip", "wheel", "--no-deps", "./sdk/python", "--wheel-dir", str(sdk))
    wheels = list(sdk.glob("agent_runtime_sdk-*.whl"))
    match = re.fullmatch(r"agent_runtime_sdk-(\d+\.\d+\.\d+)-py3-none-any\.whl", wheels[0].name) if len(wheels) == 1 else None
    if not match or run(source, "git", "rev-parse", "HEAD", capture=True) != revision:
        raise AppError("Invalid SDK wheel or changed kernel checkout")
    executable = stage / TARGETS[ops] / ("eidos-server.exe" if ops == "win32" else "eidos-server")
    if run(stage, str(executable), "--version", capture=True) != f"eidos-server {match.group(1)}":
        raise AppError("SDK and native server versions differ")
    for name in ("LICENSE", "NOTICE"):
        shutil.copy2(source / name, stage / name)
    files = {
        name: {"sha256": digest(stage / name), "bytes": (stage / name).stat().st_size}
        for name in [*assets, "sdk/" + wheels[0].name]
    }
    manifest = stage / "manifest.json"
    manifest.write_text(json.dumps({
        "protocolVersion": 1, "version": match.group(1), "revision": revision, "files": files,
    }), encoding="utf-8")
    bundle = parse_kernel_manifest(manifest.read_bytes())
    run(ROOT, sys.executable, "build.py", "kernel", str(stage), "--sha256", digest(manifest))
    return bundle


def prepare_script(source: Path, prebuilt: str | None) -> Path:
    """使用指定产物，或按锁文件构建并运行宿主工作进程定向测试。"""
    if prebuilt:
        dist = Path(prebuilt)
        if not dist.is_absolute():
            raise AppError("SKY_DIST must be absolute")
    else:
        run(source, "npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund")
        run(source, "npm", "run", "build")
        run(source, "node", "--test", "--test-timeout=30000", "tests/host-worker.test.mjs")
        dist = source / "dist/cua_node"
    manifest = json.loads((dist / "manifest.json").read_bytes())
    api = manifest.get("node_repl") if isinstance(manifest, dict) else None
    if not isinstance(api, dict) or type(api.get("protocol")) is not int or api != {"protocol": 1, "worker": WORKER}:
        raise AppError("Expected Sky Node REPL protocol 1")
    files = manifest.get("files")
    if not isinstance(files, dict) or files.get(WORKER) != digest(dist / WORKER):
        raise AppError("Worker integrity check failed")
    return dist


def prepare_installer(source: Path, dist: Path, out: Path, base: str, target: str) -> Runtime:
    """先离线制包，再把该次清单编入安装器，复核目标、版本、地址及摘要。"""
    cargo = ROOT / "artifacts/release/cargo"
    exe = cargo / "release" / ("zyra.exe" if sys.platform == "win32" else "zyra")
    command = ("cargo", "build", "--locked", "--release", "--target-dir", str(cargo))
    out.mkdir(parents=True)
    run(source, *command)
    run(source, str(exe), "pack", str(dist), str(out), base)
    catalog = out / "sky.json"
    run(source, *command, extra={"ZYRA_SKY_CATALOG": str(catalog)})
    installer = Path(shutil.copy2(exe, out.parent / exe.name))
    embedded = run(source, str(installer), "catalog", "sky", capture=True)
    data = Catalog.model_validate_json(embedded, strict=True)
    entry = data.releases[0]
    archive = out / f"sky-{target}-{entry.sha256}.zip"
    if (
        data.target != target or json.loads(embedded) != json.loads(catalog.read_bytes())
        or not re.fullmatch("[a-f0-9]{64}", entry.sha256)
        or entry.url != f"{base}/{archive.name}" or entry.sha256 != digest(archive)
        or entry.bytes != archive.stat().st_size or entry.manifestSha256 != digest(dist / "manifest.json")
        or entry.version != json.loads((dist / "manifest.json").read_bytes())["version"]
    ):
        raise AppError("Installer and Sky archive disagree")
    return Runtime(installer, archive, entry)


def check_package(tarball: Path, name: str, expected: dict[str, str]) -> None:
    """直接核对将发布的压缩包，避免同步或打包时丢失关键依赖。"""
    pending = dict(expected)
    metadata = None
    with tarfile.open(tarball, "r:gz") as archive:
        for member in archive:
            if member.name != "package/package.json" and member.name not in expected:
                continue
            if not member.isfile():
                raise AppError(f"Invalid package member: {member.name}")
            stream = archive.extractfile(member)
            if stream is None:
                raise AppError("Unreadable package")
            with stream:
                if member.name == "package/package.json":
                    if metadata is not None:
                        raise AppError("Duplicate package metadata")
                    metadata = json.load(stream)
                elif hashlib.file_digest(stream, "sha256").hexdigest() != pending.pop(member.name, None):
                    raise AppError(f"Package integrity check failed: {member.name}")
    if (
        pending or not isinstance(metadata, dict) or metadata.get("name") != name
        or metadata.get("version") != const.APP_VERSION
    ):
        raise AppError(f"Incomplete package or unexpected version: {name} {list(pending)}")
    if name == LAUNCHER and metadata.get("optionalDependencies") != {
        f"{LAUNCHER}-{ops}": const.APP_VERSION for ops in TARGETS
    }:
        raise AppError("Launcher dependency mismatch")


def pack(folder: Path, workspace: str, name: str, expected: dict[str, str]) -> Path:
    """复用工作区的打包前检查，只发布已经核对的同一份归档。"""
    run(ROOT / "npm", "npm", "pack", "-w", f"./packages/{workspace}", "--pack-destination", str(folder))
    path = folder / f"{name.removeprefix('@').replace('/', '-')}-{const.APP_VERSION}.tgz"
    check_package(path, name, expected)
    return path


def client_files(ops: str, host: KernelManifest, installer: Path) -> dict[str, str]:
    """以经过校验的原始清单核对平台程序及随包安装器。"""
    windows = ops == "win32"
    folder = const.WINDOWS_ENGINE if windows else "Client.app/Contents/MacOS"
    prefix = "package/applications/" + folder + "/"
    kernel = prefix + const.SCHEMATIC + "/" + const.KERNEL + ("/windows/" if windows else "/macos/")
    executable = const.APP_NAME + (".exe" if windows else "")
    client = ROOT / "artifacts/client"
    binary = client / const.WINDOWS_ENGINE if windows else client / f"{const.APP_DESC}.app/Contents/MacOS"
    return {
        prefix + executable: digest(binary / executable),
        prefix + installer.name: digest(installer),
        **{kernel + dest: host.files[src].sha256 for src, dest in kernel_assets(ops).items()},
    }


def download_base(configured: str, publish: bool) -> str:
    """预演可以使用本机地址。线上必须使用无凭据的公开下载目录。"""
    if not configured and not publish:
        return PREVIEW
    base = configured.rstrip("/")
    url = urlsplit(base)
    if (
        not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?(?:/[A-Za-z0-9._-]+)*", base)
        or not url.hostname or url.hostname in {"localhost", "127.0.0.1"}
        or any(part in {".", ".."} for part in url.path.split("/"))
    ):
        raise AppError("Set SKY_RELEASE_BASE_URL to a public HTTPS download directory")
    return base


def storage_config() -> dict[str, str]:
    """为现有存储适配器单独映射公开下载桶配置，不继承私有桶地址。"""
    config = {
        "RUNTIME_R2_" + key: os.environ.get("SKY_R2_" + key, "").strip()
        for key in ("ACCOUNT_ID", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")
    }
    if not all(config.values()):
        raise AppError("Configure dedicated SKY_R2_* credentials before publishing")
    return config


def upload(runtime: Runtime, config: dict[str, str]) -> None:
    """向公开下载桶追加不可变归档，并用随包安装器从真实地址回读验证。"""
    from tools.runtime_release import Member
    from tools.runtime_storage import ReleaseBucket

    bucket = ReleaseBucket(config)
    entry = runtime.entry
    key = urlsplit(entry.url).path.lstrip("/")
    bucket.ensure_archive(key, runtime.archive, Member(size=entry.bytes, hash=entry.sha256))
    with tempfile.TemporaryDirectory() as sandbox:
        env = {"ZYRA_INSTALL_ROOT": sandbox}
        for action in ("ensure", "verify"):
            receipt = json.loads(run(
                ROOT, str(runtime.installer), action, "sky", "--client", "mind", extra=env, capture=True,
            ))
            if (
                not isinstance(receipt, dict) or receipt.get("component") != "sky"
                or receipt.get("manifestSha256") != entry.manifestSha256 or receipt.get("version") != entry.version
            ):
                raise AppError("Public Sky download verification failed")


def remote_integrity(name: str) -> str | None:
    """只将明确的版本缺失视为未发布。"""
    url = f"{REGISTRY}/{name.replace('/', '%2f')}/{const.APP_VERSION}"
    try:
        with urlopen(url, timeout=30) as response:
            record = json.load(response)
    except HTTPError as error:
        if error.code == 404:
            return None
        raise
    if not isinstance(record, dict) or record.get("name") != name or record.get("version") != const.APP_VERSION:
        raise AppError("Unexpected npm registry response")
    dist = record.get("dist")
    integrity = dist.get("integrity") if isinstance(dist, dict) else None
    if not isinstance(integrity, str) or not integrity.startswith("sha512-"):
        raise AppError(f"Expected npm integrity for {name}")
    return integrity


def publish_package(name: str, archive: Path) -> None:
    """只发送已经验过的压缩包，不覆盖同版本的不同内容。"""
    with archive.open("rb") as stream:
        sha = hashlib.file_digest(stream, "sha512").digest()
    wanted = "sha512-" + base64.b64encode(sha).decode("ascii")
    actual = remote_integrity(name)
    if actual is None:
        run(ROOT / "npm", "npm", "publish", str(archive), "--access", "public", "--ignore-scripts",
            "--registry", REGISTRY, authenticated=True)
        actual = remote_integrity(name)
    if actual != wanted:
        raise AppError(f"npm integrity mismatch: {name}@{const.APP_VERSION}")


def finish_launcher(launcher: Path, *, require_both: bool) -> None:
    """两种平台的同一版本均已可下载才开放统一入口。"""
    for ops in TARGETS:
        name = f"{LAUNCHER}-{ops}"
        if remote_integrity(name) is None:
            if require_both:
                raise AppError(f"Missing {name}@{const.APP_VERSION}")
            print(f"等待 {name}@{const.APP_VERSION}，未发布启动器")
            return
    publish_package(LAUNCHER, launcher)


def build_platform(ops: str, out: Path, base: str, installer: bool) -> tuple[Runtime, Path]:
    """装配本机客户端，按需生成系统安装包，然后检查实际 npm 包。"""
    target = "win32-x64" if ops == "win32" else "darwin-arm64"
    host = prepare_host(ops, ROOT.parent / "Eidos", out / "kernel")
    dist = prepare_script(ROOT.parent / "Sky", os.environ.get("SKY_DIST"))
    runtime = prepare_installer(ROOT.parent / "Zyra", dist, out / "sky", base, target)
    run(ROOT, sys.executable, "build.py", extra={"ZYRA_BIN": str(runtime.installer)})
    if installer:
        if ops == "win32":
            run(ROOT, "ISCC.exe", "build.iss")
        else:
            run(ROOT, "bash", "build.sh")
    run(ROOT / "npm", "npm", "run", "sync:applications", "--", "--current")
    archive = pack(out, f"runtime-{ops}", f"{LAUNCHER}-{ops}", client_files(ops, host, runtime.installer))
    return runtime, archive


def release(ops: str, machine: str, *, publish: bool, launcher_only: bool, installer: bool) -> None:
    """仅显式发布才使用存储和注册表凭据。"""
    if not launcher_only and (ops, machine.lower()) not in {
        ("darwin", "arm64"), ("win32", "amd64"), ("win32", "x86_64"),
    }:
        raise AppError("Use native macOS arm64 or Windows x64")
    if not re.fullmatch(r"\d+\.\d+\.\d+", const.APP_VERSION):
        raise AppError("Expected a stable client version")
    base = download_base(os.environ.get("SKY_RELEASE_BASE_URL", ""), publish) if not launcher_only else ""
    if publish:
        run(ROOT, "npm", "whoami", "--registry", REGISTRY, authenticated=True)
        if not launcher_only and remote_integrity(f"{LAUNCHER}-{ops}") is not None:
            raise AppError("Platform package already published. Check APP_VERSION or use --publish --launcher-only.")
    config = storage_config() if publish and not launcher_only else None
    folder = ROOT / "artifacts/release" / const.APP_VERSION
    folder.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=f"{ops}-", dir=folder))
    print(f"发行目录 {out}", flush=True)
    run(ROOT / "npm", "npm", "run", "sync:product")
    run(ROOT / "npm", "npm", "run", "check")
    launcher = pack(out, "launcher", LAUNCHER, {
        "package/bin/cli.js": digest(ROOT / "npm/packages/launcher/bin/cli.js"),
    })
    if not launcher_only:
        runtime, package = build_platform(ops, out, base, installer)
        if config is None:
            print(f"本机预演完成，未上传。Sky 下载目录 {base}")
            return
        upload(runtime, config)
        publish_package(f"{LAUNCHER}-{ops}", package)
    if publish:
        finish_launcher(launcher, require_both=launcher_only)


def main(argv: list[str]) -> None:
    """命令行默认预演，禁止使用缩写意外开启发布。"""
    parser = argparse.ArgumentParser(prog="python build.py release", allow_abbrev=False)
    parser.add_argument("--publish", action="store_true", help="上传 Sky，发布本平台 npm 包，双端齐备后发布启动器")
    parser.add_argument("--launcher-only", action="store_true", help="只核验双端并补发启动器，需 --publish")
    parser.add_argument("--installer", action="store_true", help="同时生成本平台系统安装包")
    args = parser.parse_args(argv)
    if args.launcher_only and (not args.publish or args.installer):
        parser.error("--launcher-only requires --publish and excludes --installer")
    try:
        release(sys.platform, platform.machine(), publish=args.publish,
                launcher_only=args.launcher_only, installer=args.installer)
    except (OSError, subprocess.CalledProcessError, ValueError, tarfile.TarError) as error:
        raise AppError(f"Client release failed: {error}") from error


if __name__ == '__main__':
    pass
