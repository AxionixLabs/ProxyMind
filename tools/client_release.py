# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""构建本机正式客户端、安装包和手动发布所需的归档。"""

import asyncio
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
from dataclasses import dataclass
from pathlib import Path

from build import (
    KERNEL_NOTICES,
    KernelBuild,
    KernelManifest,
    kernel_assets,
    kernel_digest,
    kernel_programs,
    parse_kernel_manifest,
    post_build,
    prepare_kernel,
    verify_installer,
)
from infrastructure.errors import AppError
from infrastructure.update.sky_manifest import verify_sky_manifest
from metadata import const
from tools import (
    runtime_export,
    runtime_feed,
    runtime_rg,
)
from tools.runtime_export import Prepared
from tools.runtime_feed import (
    Catalog,
    Channel,
    Publisher,
)

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = const.NPM_PACKAGE
TARGETS = {"win32": "win-x64", "darwin": "macos-arm64"}
SKY_REPOSITORY = "https://github.com/PlaxtonFlarion/Sky.git"
SKY_REVISION = "a4fc6f9764fe5a7e67b8fa72d2dab2ceb42827a2"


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
) -> str:
    """用参数数组运行构建步骤，限制发布凭据和旧安装器配置的继承。"""
    env = runtime_export.build_environment(os.environ)
    if args[0] == "git":
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
                    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
            env.pop(key, None)
    env.update(extra or {})
    program = shutil.which(args[0], path=env["PATH"])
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
    """在临时目录从同级源码构建本机内核和 SDK。"""
    assets = kernel_assets(ops)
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


def prepare_script(stage: Path, prebuilt: str | None) -> Path:
    """采用指定的离线发行目录，或在独立工作区构建固定提交并验证宿主工作进程。"""
    if prebuilt:
        dist = Path(prebuilt)
        if not dist.is_absolute():
            raise AppError("SKY_DIST must be absolute")
        return dist
    source = stage / "Sky"
    source.mkdir()
    run(source, "git", "init", "--quiet")
    run(source, "git", "fetch", "--depth=1", "--no-tags", SKY_REPOSITORY, SKY_REVISION)
    run(source, "git", "checkout", "--quiet", "--detach", "FETCH_HEAD")
    if (
        run(source, "git", "rev-parse", "HEAD", capture=True) != SKY_REVISION
        or run(source, "git", "status", "--porcelain", capture=True)
    ):
        raise AppError("Expected a clean Sky checkout at " + SKY_REVISION)
    run(source, "npm", "ci", "--ignore-scripts", "--no-audit", "--no-fund")
    run(source, "npm", "run", "build")
    run(source, "node", "--test", "--test-timeout=30000", "tests/host-worker.test.mjs")
    return source / "dist/cua_node"


def feed_configuration(
    publisher: Publisher, target: str, out: Path, minima: dict[str, int],
) -> dict[str, str]:
    """给安装器提供固定公钥和下载地址，允许两组运行库按任意顺序首次打包。"""
    env = {}
    for component in runtime_feed.LIMITS:
        channel = Channel(publisher.base, component, target)
        minimum = minima.get(component)
        if minimum is None:
            prior = runtime_export.current(publisher, channel)
            minimum = prior.sequence if prior else 1
        path = out / f"{component}-feed.json"
        path.write_text(json.dumps({
            "url": channel.url, "publicKey": publisher.public_key, "minSequence": minimum,
        }), encoding="utf-8")
        env[f"ZYRA_{component.upper()}_FEED"] = str(path)
    return env


def prepare_object(
    exe: Path, dist: Path, out: Path, publisher: Publisher, channel: Channel,
) -> Prepared:
    """按安装器规则制包，在编入发行基线前比对版本、大小及两类摘要。"""
    component = channel.component
    manifest_pin = None
    if component == "sky":
        command = ("pack",)
        try:
            sky = verify_sky_manifest(dist, channel.target)
        except (OSError, ValueError, RecursionError) as exc:
            raise AppError(f"Invalid Sky manifest: {exc}") from exc
        version, manifest_pin = sky.version, sky.sha256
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
    asset = runtime_export.prepare(publisher, channel, entry, archive)
    document = publisher.authenticate(channel, asset.signed)
    catalog.write_text(document.catalog.model_dump_json(by_alias=True), encoding="utf-8")
    return asset


def prepare_installer(
    source: Path, inputs: dict[str, Path], out: Path, publisher: Publisher, target: str,
) -> Runtime:
    """校验打包结果，再编入签名源与发行基线，复核全部内嵌清单。"""
    cargo = ROOT / "artifacts/release/cargo"
    exe = cargo / "release" / ("zyra.exe" if sys.platform == "win32" else "zyra")
    command = ("cargo", "build", "--locked", "--release", "--target-dir", str(cargo))
    out.mkdir(parents=True)
    run(source, *command)
    artifacts = tuple(
        prepare_object(exe, dist, out, publisher, Channel(publisher.base, component, target))
        for component, dist in inputs.items()
    )
    extra = feed_configuration(
        publisher, target, out,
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
            if (name == f"{LAUNCHER}-darwin" and member.name.endswith(("/" + const.APP_NAME, "/zyra"))
                    and member.mode & 0o111 != 0o111):
                raise AppError(f"Missing executable permissions: {member.name}")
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
    """复用工作区的打包前检查，复核即将交给维护者的归档。"""
    run(ROOT / "npm", "npm", "pack", "-w", f"./packages/{workspace}", "--pack-destination", str(folder))
    path = folder / f"{name.removeprefix('@').replace('/', '-')}-{const.APP_VERSION}.tgz"
    check_package(path, name, expected)
    return path


def client_files(ops: str, host: KernelManifest, installer: Path) -> dict[str, str]:
    """以经过校验的原始清单核对平台程序及随包安装器。"""
    windows = ops == "win32"
    prefix = "package/applications/" + const.WINDOWS_ENGINE + "/"
    kernel = prefix + const.SCHEMATIC + "/" + const.KERNEL + "/"
    executable = const.APP_NAME + (".exe" if windows else "")
    client = ROOT / "artifacts/client"
    binary = client / const.WINDOWS_ENGINE if windows else client / f"{const.APP_DESC}.app/Contents/MacOS"
    return {
        prefix + executable: digest(binary / executable),
        prefix + installer.name: digest(installer),
        **{kernel + dest: host.files[src].sha256 for src, dest in KERNEL_NOTICES.items()},
    }


def system_installer(ops: str) -> None:
    """调用当前平台的系统安装包工具。"""
    if ops == "win32":
        run(ROOT, "ISCC.exe", "build.iss")
    else:
        run(ROOT, "bash", "build.sh")


def release(ops: str, machine: str) -> None:
    """仅生成本平台的可交付产物，所有远端写入由维护者自行操作。"""
    if (ops, machine.lower()) not in {("darwin", "arm64"), ("win32", "amd64"), ("win32", "x86_64")}:
        raise AppError("Use native macOS arm64 or Windows x64")
    if not re.fullmatch(r"\d+\.\d+\.\d+", const.APP_VERSION):
        raise AppError("Expected a stable client version")
    publisher = runtime_export.local_publisher(ops, os.environ)
    folder = ROOT / "artifacts/release" / const.APP_VERSION
    folder.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix=f"{ops}-", dir=folder))
    print(f"发行目录 {out}", flush=True)

    run(ROOT / "npm", "npm", "run", "sync:product")
    run(ROOT / "npm", "npm", "run", "check")
    kernel = prepare_kernel(ROOT)
    check_server(ops, kernel.source, kernel.bundle.version)
    with tempfile.TemporaryDirectory(prefix="pika-release-") as stage:
        inputs = {
            "kernel": kernel.source,
            "sky": prepare_script(Path(stage), os.environ.get("SKY_DIST")),
            "rg": runtime_rg.prepare(ops, out / "rg", os.environ.get("RG_ARCHIVE")),
        }
        runtime = prepare_installer(
            ROOT.parent / "Zyra", inputs, out / "catalogs", publisher, runtime_feed.TARGETS[ops],
        )
    installer = runtime.installer
    checksum = verify_installer(ops, kernel.bundle, installer)
    asyncio.run(post_build(KernelBuild(kernel.source, kernel.bundle, installer, checksum)))
    system_installer(ops)
    run(ROOT / "npm", "npm", "run", "sync:applications", "--", "--current")
    packages = out / "npm"
    packages.mkdir()
    pack(packages, f"runtime-{ops}", f"{LAUNCHER}-{ops}", client_files(ops, kernel.bundle, installer))
    pack(packages, "launcher", LAUNCHER, {
        "package/bin/cli.js": digest(ROOT / "npm/packages/launcher/bin/cli.js"),
    })
    runtime_export.export(ROOT / "artifacts/r2", publisher, runtime.artifacts)
    print(f"npm 包目录 {packages}，两个平台同版本包发布后再发主包。未自动发布。", flush=True)
    print(f"系统安装包目录 {ROOT / 'artifacts/installers'}", flush=True)


def main() -> None:
    """执行本机正式构建，并将外部工具失败报告给统一入口。"""
    try:
        release(sys.platform, platform.machine())
    except (OSError, subprocess.CalledProcessError, ValueError, tarfile.TarError) as error:
        raise AppError(f"Client build failed: {error}") from error


if __name__ == '__main__':
    pass
