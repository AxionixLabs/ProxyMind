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
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import urlopen

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from build import (
    KERNEL_NOTICES,
    KernelManifest,
    kernel_assets,
    kernel_digest,
    kernel_programs,
    parse_kernel_manifest,
    verify_kernel_files,
)
from infrastructure.errors import AppError
from metadata import const
from tools import (
    runtime_feed,
    runtime_rg,
)
from tools.runtime_feed import (
    PREVIEW,
    Catalog,
    CatalogEntry,
    Channel,
    Publisher,
)
from tools.runtime_storage import (
    ReleaseBucket,
    Storage,
    existing,
    manifest_digest,
    native_targets,
    stage_archive,
    switch,
)

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "https://registry.npmjs.org"
LAUNCHER = "@craftline/mind"
WORKER = "bin/node_modules/@eidos/repl/worker.js"
TARGETS = {"win32": "win-x64", "darwin": "macos-arm64"}


@dataclass(frozen=True)
class Prepared:
    """单个已核验的不可变对象和待激活的签名清单。"""

    archive: Path
    entry: CatalogEntry
    channel: Channel
    revision: str | None
    signed: bytes
    sequence: int


@dataclass(frozen=True)
class Runtime:
    """安装器与本次核验的发行对象。"""

    installer: Path
    artifacts: tuple[Prepared, ...]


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
        if not key.upper().startswith(("PUBLIC_RUNTIME_", "SKY_R2_", "RUNTIME_R2_", "ZYRA_", "EIDOS_"))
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
        manifest = index.read_bytes()
        bundle = parse_kernel_manifest(manifest)
        paths = [*assets, "sdk/" + bundle.wheel]
        verify_kernel_files(bundle, dist, {name: name for name in paths})
        for name in paths:
            destination = stage / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist / name, destination)
            if name.startswith(TARGETS[ops] + "/"):
                destination.chmod(0o755)
        verify_kernel_files(bundle, stage, {name: name for name in paths})
        (stage / "manifest.json").write_bytes(manifest)
        check_server(ops, stage, bundle.version)
        return bundle

    if not (source / "tools/host_bundle.py").is_file():
        raise AppError(f"Expected host distribution or source checkout under {source}")
    revision = run(source, "git", "rev-parse", "HEAD", capture=True)
    run(source, "node", "tools/build-runtime.mjs", "kernel", "--release")
    run(source, sys.executable, "tools/host_bundle.py", "stage", TARGETS[ops], "--output", str(stage))
    sdk = stage / "sdk"
    run(source, sys.executable, "-m", "pip", "wheel", "--no-deps", "./sdk/python", "--wheel-dir", str(sdk))
    wheels = list(sdk.glob("agent_runtime_sdk-*.whl"))
    match = re.fullmatch(r"agent_runtime_sdk-(\d+\.\d+\.\d+)-py3-none-any\.whl", wheels[0].name) if len(wheels) == 1 else None
    if not match or run(source, "git", "rev-parse", "HEAD", capture=True) != revision:
        raise AppError("Invalid SDK wheel or changed kernel checkout")
    check_server(ops, stage, match.group(1))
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
    return parse_kernel_manifest(manifest.read_bytes())


def check_server(ops: str, stage: Path, version: str) -> None:
    """在制包前核对同批次原生入口与配套 SDK 的精确版本。"""
    executable = stage / TARGETS[ops] / kernel_programs(ops)[0]
    if run(stage, str(executable), "--version", capture=True) != f"eidos-server {version}":
        raise AppError("SDK and native server versions differ")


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


def local_catalog(out: Path, channel: Channel, signed: bytes, entry: CatalogEntry, source: Path) -> Path:
    """预演目录沿用线上目录结构，无需上传即可验收整套下载链路。"""
    destination = out / urlsplit(entry.url).path.lstrip("/")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source != destination:
        shutil.copyfile(source, destination)
    (out / channel.key).write_bytes(signed)
    return destination


def feed_configuration(
    publisher: Publisher, target: str, out: Path, bucket: Storage | None,
    *, preview_sidecars: bool, standalone: bool, minima: dict[str, int],
) -> dict[str, str]:
    """编入可信公钥和分组件的更新地址，绝不向安装器传递签发凭据。"""
    env = {}
    for component in runtime_feed.LIMITS:
        channel = Channel(publisher.base, component, target)
        minimum = minima.get(component, 1)
        if component not in minima and not standalone and bucket is not None:
            current = existing(channel, bucket, publisher, bucket.revision(channel.key))
            if current is None or current.expiresAt <= time.time():
                raise AppError(f"Publish or renew {component} for {target} before publishing the client")
            minimum = current.sequence
        path = out / f"{component}-feed.json"
        path.write_text(json.dumps({
            "url": channel.url, "publicKey": publisher.public_key, "minSequence": minimum,
        }), encoding="utf-8")
        env[f"ZYRA_{component.upper()}_FEED"] = str(path)
    if preview_sidecars:
        from tools.runtime_release import validate

        for runtime in native_targets(sys.platform):
            artifact = validate(runtime, runtime.folder)
            channel = Channel(publisher.base, runtime.name, target)
            entry = channel.entry(runtime.version, artifact.size, artifact.hash, manifest_digest(artifact))
            local_catalog(out, channel, publisher.issue(channel, entry, None), entry, runtime.folder / artifact.filename)
    return env


def prepare_object(
    exe: Path, dist: Path, out: Path, publisher: Publisher, channel: Channel, bucket: Storage | None,
) -> Prepared:
    """使用安装器自身的原生打包规则，核验包与发行源配置。"""
    component = channel.component
    revision = bucket.revision(channel.key) if bucket is not None else None
    prior = existing(channel, bucket, publisher, revision) if bucket is not None else None
    manifest_pin = None
    if component == "sky":
        command = ("pack",)
        version = json.loads((dist / "manifest.json").read_bytes())["version"]
        manifest_pin = digest(dist / "manifest.json")
    elif component == "kernel":
        ops = sys.platform
        bundle = parse_kernel_manifest((dist / "manifest.json").read_bytes())
        manifest_pin = kernel_digest(ops, bundle)
        dist = dist / TARGETS[ops]
        version = bundle.version
        command = ("pack-native", "kernel", version)
    elif component == "rg":
        version = runtime_rg.VERSION
        command = ("pack-native", "rg", version)
    else:
        raise AppError("Unexpected release component")
    run(ROOT, str(exe), *command, str(dist), str(out), channel.directory)
    catalog = out / f"{component}.json"
    data = Catalog.model_validate_json(catalog.read_bytes())
    packed = data.releases[0]
    archive = out / f"{component}-{channel.target}-{packed.sha256}.zip"
    if (
        data.target != channel.target or data.component != component or len(data.releases) != 1
        or packed.url != f"{channel.directory}/{archive.name}" or packed.sha256 != digest(archive)
        or packed.bytes != archive.stat().st_size or packed.version != version
        or (manifest_pin is not None and packed.manifestSha256 != manifest_pin)
    ):
        raise AppError(f"Installer and {component} archive disagree")
    entry = channel.entry(packed.version, packed.bytes, packed.sha256, packed.manifestSha256)
    signed = publisher.issue(channel, entry, prior)
    document = publisher.authenticate(channel, signed)
    catalog.write_text(document.catalog.model_dump_json(by_alias=True), encoding="utf-8")
    destination = out / urlsplit(entry.url).path.lstrip("/")
    destination.parent.mkdir(parents=True)
    archive.rename(destination)
    local_catalog(out, channel, signed, entry, destination)
    return Prepared(destination, entry, channel, revision, signed, document.sequence)


def prepare_installer(
    source: Path, inputs: dict[str, Path], out: Path, publisher: Publisher, target: str, bucket: Storage | None,
    *, preview_sidecars: bool = False,
) -> Runtime:
    """校验打包结果，再编入签名源与发行基线，复核全部内嵌清单。"""
    cargo = ROOT / "artifacts/release/cargo"
    exe = cargo / "release" / ("zyra.exe" if sys.platform == "win32" else "zyra")
    command = ("cargo", "build", "--locked", "--release", "--target-dir", str(cargo))
    out.mkdir(parents=True)
    run(source, *command)
    artifacts = tuple(
        prepare_object(exe, dist, out, publisher, Channel(publisher.base, component, target), bucket)
        for component, dist in inputs.items()
    )
    extra = feed_configuration(
        publisher, target, out, bucket, preview_sidecars=preview_sidecars, standalone=len(inputs) == 1,
        minima={asset.channel.component: asset.sequence for asset in artifacts},
    )
    for component in inputs:
        extra[f"ZYRA_{component.upper()}_CATALOG"] = str(out / f"{component}.json")
    run(source, *command, extra=extra)
    installer = Path(shutil.copy2(exe, out.parent / exe.name))
    for asset in artifacts:
        embedded = run(source, str(installer), "catalog", asset.channel.component, capture=True)
        if Catalog.model_validate_json(embedded) != publisher.authenticate(asset.channel, asset.signed).catalog:
            raise AppError(f"Embedded {asset.channel.component} baseline mismatch")
    return Runtime(installer, artifacts)


def check_package(tarball: Path, name: str, expected: dict[str, str]) -> None:
    """直接核对将发布的压缩包，避免同步或打包时丢失关键依赖。"""
    pending = dict(expected)
    metadata = None
    with tarfile.open(tarball, "r:gz") as archive:
        for member in archive:
            if "/schematic/kernel/" in member.name.lower() and member.name not in expected and not member.isdir():
                raise AppError(f"Unexpected bundled kernel asset: {member.name}")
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
    kernel = prefix + const.SCHEMATIC + "/" + const.KERNEL + "/"
    executable = const.APP_NAME + (".exe" if windows else "")
    client = ROOT / "artifacts/client"
    binary = client / const.WINDOWS_ENGINE if windows else client / f"{const.APP_DESC}.app/Contents/MacOS"
    return {
        prefix + executable: digest(binary / executable),
        prefix + installer.name: digest(installer),
        **{kernel + dest: host.files[src].sha256 for src, dest in KERNEL_NOTICES.items()},
    }


def upload(runtime: Runtime, bucket: Storage) -> None:
    """公开归档校验通过后条件切换，使用随包安装器实际发现、安装并离线核验。"""
    for asset in runtime.artifacts:
        stage_archive(bucket, asset.entry, asset.archive)
    for asset in runtime.artifacts:
        key = urlsplit(asset.entry.url).path.lstrip("/")
        bucket.verify_version(key.rsplit("/", 1)[0], asset.entry.sha256, bind=True)
    for asset in runtime.artifacts:
        switch(bucket, asset.channel, asset.revision, asset.signed)
        check_installed(runtime.installer, asset)


def check_installed(installer: Path, asset: Prepared) -> None:
    """在全新目录检查清单发现、安装和断网复核回执。"""
    entry = asset.entry
    component = asset.channel.component
    with tempfile.TemporaryDirectory() as sandbox:
        env = {"ZYRA_INSTALL_ROOT": sandbox}
        for action in ("check", "ensure", "verify"):
            pin: tuple[str, ...] = ()
            if component == "kernel" and action != "check":
                pin = ("--expected-version", entry.version)
                if action == "ensure":
                    pin += ("--require-dynamic-tools",)
            result = json.loads(run(
                ROOT, str(installer), action, component, "--client", "mind", *pin, extra=env, capture=True,
            ))
            expected: dict[str, str | int] = {"component": component, "target": asset.channel.target}
            if action == "check":
                expected.update(sequence=asset.sequence, latestManifestSha256=entry.manifestSha256)
            else:
                expected.update(version=entry.version, manifestSha256=entry.manifestSha256)
                if component == "kernel":
                    root = Path(sandbox) / "bin" / entry.manifestSha256[:16]
                    expected.update(root=str(root), entry=str(root / kernel_programs(sys.platform)[0]))
            if not isinstance(result, dict) or any(result.get(k) != v for k, v in expected.items()):
                raise AppError(f"Public {component} download verification failed")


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


def build_runtime(
    ops: str, out: Path, publisher: Publisher, bucket: Storage | None, *, only: str | None, preview_sidecars: bool,
) -> Runtime:
    """内核与客户端一起锁版，脚本和搜索工具也可单独发行。"""
    inputs = {}
    if only is None:
        inputs["kernel"] = out / "kernel"
    if only in (None, "sky"):
        inputs["sky"] = prepare_script(ROOT.parent / "Sky", os.environ.get("SKY_DIST"))
    if only in (None, "rg"):
        inputs["rg"] = runtime_rg.prepare(ops, out / "rg", os.environ.get("RG_ARCHIVE"))
    if not inputs:
        raise AppError("Unknown runtime release")
    return prepare_installer(
        ROOT.parent / "Zyra", inputs, out / "public", publisher, runtime_feed.TARGETS[ops], bucket,
        preview_sidecars=preview_sidecars,
    )


def build_platform(
    ops: str, out: Path, publisher: Publisher, bucket: Storage | None, installer: bool, preview_sidecars: bool,
) -> tuple[Runtime, Path]:
    """装配本机客户端，按需生成系统安装包，然后检查实际 npm 包。"""
    host = prepare_host(ops, ROOT.parent / "Eidos", out / "kernel")
    runtime = build_runtime(ops, out, publisher, bucket, only=None, preview_sidecars=preview_sidecars)
    if bucket is not None:
        with tempfile.TemporaryDirectory() as sandbox:
            for target in native_targets(ops):
                run(ROOT, str(runtime.installer), "check", target.name, "--client", "mind",
                    extra={"ZYRA_INSTALL_ROOT": sandbox})
    run(ROOT, sys.executable, "build.py", extra={
        "ZYRA_BIN": str(runtime.installer), "EIDOS_BUILD_DIST": str(out / "kernel"),
    })
    if installer:
        if ops == "win32":
            run(ROOT, "ISCC.exe", "build.iss")
        else:
            run(ROOT, "bash", "build.sh")
    run(ROOT / "npm", "npm", "run", "sync:applications", "--", "--current")
    archive = pack(out, f"runtime-{ops}", f"{LAUNCHER}-{ops}", client_files(ops, host, runtime.installer))
    return runtime, archive


def release(
    ops: str, machine: str, *, publish: bool, launcher_only: bool, installer: bool,
    only: str | None = None, preview_sidecars: bool = False,
) -> None:
    """仅显式发布才使用存储和注册表凭据。"""
    if not launcher_only and (ops, machine.lower()) not in {
        ("darwin", "arm64"), ("win32", "amd64"), ("win32", "x86_64"),
    }:
        raise AppError("Use native macOS arm64 or Windows x64")
    if not re.fullmatch(r"\d+\.\d+\.\d+", const.APP_VERSION):
        raise AppError("Expected a stable client version")
    if preview_sidecars and (publish or only or launcher_only):
        raise AppError("Sidecar preview cannot be published")
    if publish and not only:
        run(ROOT, "npm", "whoami", "--registry", REGISTRY, authenticated=True)
        if not launcher_only and remote_integrity(f"{LAUNCHER}-{ops}") is not None:
            raise AppError("Platform package already published. Check APP_VERSION or use --publish --launcher-only.")
    bucket = ReleaseBucket(os.environ) if publish and not launcher_only else None
    publisher = Publisher.production(os.environ) if bucket is not None else Publisher(PREVIEW, Ed25519PrivateKey.generate())
    folder = ROOT / "artifacts/release" / const.APP_VERSION
    folder.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=f"{ops}-", dir=folder))
    print(f"发行目录 {out}", flush=True)
    if only:
        runtime = build_runtime(ops, out, publisher, bucket, only=only, preview_sidecars=False)
        if bucket is None:
            print(f"{only} 预演完成，未上传。下载目录 {publisher.base}")
        else:
            upload(runtime, bucket)
        return
    run(ROOT / "npm", "npm", "run", "sync:product")
    run(ROOT / "npm", "npm", "run", "check")
    launcher = pack(out, "launcher", LAUNCHER, {
        "package/bin/cli.js": digest(ROOT / "npm/packages/launcher/bin/cli.js"),
    })
    if not launcher_only:
        runtime, package = build_platform(ops, out, publisher, bucket, installer, preview_sidecars)
        if bucket is None:
            print(f"本机预演完成，未上传。下载目录 {publisher.base}")
            return
        upload(runtime, bucket)
        publish_package(f"{LAUNCHER}-{ops}", package)
    if publish:
        finish_launcher(launcher, require_both=launcher_only)


def main(argv: list[str]) -> None:
    """命令行默认预演，禁止使用缩写意外开启发布。"""
    parser = argparse.ArgumentParser(prog="python build.py release", allow_abbrev=False)
    parser.add_argument("--publish", action="store_true", help="上传内核、Sky 和 RG，发布本平台 npm 包，双端齐备后发布启动器")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--rg-only", dest="only", action="store_const", const="rg", help="只准备 RG，添加 --publish 后独立发布")
    mode.add_argument("--sky-only", dest="only", action="store_const", const="sky", help="只准备 Sky，添加 --publish 后独立发布")
    mode.add_argument("--preview-sidecars", action="store_true", help="预演加入本机已构建的工具和桌面运行库")
    mode.add_argument("--launcher-only", action="store_true", help="只核验双端并补发启动器，需 --publish")
    parser.add_argument("--installer", action="store_true", help="同时生成本平台系统安装包")
    args = parser.parse_args(argv)
    if (args.only and args.installer) or (args.preview_sidecars and args.publish):
        parser.error("Invalid release mode")
    if args.launcher_only and (not args.publish or args.installer):
        parser.error("--launcher-only requires --publish and excludes --installer")
    try:
        release(sys.platform, platform.machine(), publish=args.publish,
                launcher_only=args.launcher_only, installer=args.installer, only=args.only,
                preview_sidecars=args.preview_sidecars)
    except (OSError, subprocess.CalledProcessError, ValueError, tarfile.TarError) as error:
        raise AppError(f"Client release failed: {error}") from error


if __name__ == '__main__':
    pass
