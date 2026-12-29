# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""可选运行库的本机构建、归档验收和签名发布。"""

import argparse
import hashlib
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import typing
import zipfile
from dataclasses import dataclass
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)

from infrastructure.errors import AppError
from infrastructure.sidecars.assets import (
    MACOS_DESKTOP_EXECUTABLE,
    desktop_runtime_files,
)
from infrastructure.update.runtime import Upgrade
from sidecars.helix.compile import build_command
from sidecars.helix.utilities import const as service
from tools import (
    runtime_export,
    runtime_upload,
)
from tools.runtime_feed import (
    TARGETS,
    Channel,
)

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "artifacts/runtimes"
PLATFORMS = {"darwin": "macos-arm64", "win32": "win-x64"}
CUA_VERSION = "0.1.0"


@dataclass(frozen=True)
class Target:
    """固定一次构建的组件、平台和版本，所有路径由这三项推导。"""

    name: str
    station: str
    version: str

    def __post_init__(self) -> None:
        """拒绝未知平台及可能越过版本目录的输入。"""
        if self.name not in {service.APP_NAME, "cua"} or self.station not in PLATFORMS:
            raise ValueError("Unsupported runtime target")
        if len(self.version) > 64 or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", self.version):
            raise ValueError("Expected a three-part numeric runtime version")

    @property
    def platform(self) -> str:
        """返回本地原生构建的平台目录。"""
        return PLATFORMS[self.station]

    @property
    def folder(self) -> Path:
        """定位运行库的独立版本目录。"""
        return OUTPUT / self.name / self.platform / self.version

    def filename(self, digest: str) -> str:
        """生成客户端下载时使用的文件名。"""
        return f"{self.name}-{self.platform}-{self.version}-{digest[:16]}.zip"


class Member(BaseModel):
    """记录解压后单个文件的完整性信息。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    size: int = Field(ge=0)
    hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class Artifact(Member):
    """校验本地归档和构建清单，不将文件列表写入线上清单。"""

    service: str
    station: str
    arch: str
    version: str
    filename: str
    files: dict[str, Member] = Field(min_length=1, max_length=20000)


class SignedDesktopArtifact(Artifact):
    """保存桌面应用签名与工具链声明。"""

    bundleIdentifier: typing.Literal["com.axionixlabs.desktop-sidecar"]
    minimumOS: typing.Literal["14.2"]
    signature: str
    notarized: bool
    swift: str
    xcode: str


def digest(path: Path) -> str:
    """按流计算文件摘要。"""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inventory(root: Path) -> dict[str, Member]:
    """只接受运行目录内的普通文件。"""
    files: dict[str, Member] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
            raise ValueError(f"Unexpected runtime link: {path}")
        if path.is_file() and path.suffix.lower() != ".pdb":
            files[path.relative_to(root).as_posix()] = Member(size=path.stat().st_size, hash=digest(path))
    return files


def verify_service_contents(files: dict[str, Member]) -> None:
    """阻止本地残留目录或独立命令通过新构建和已有归档再次分发。"""
    for name in files:
        parts = name.replace("\\", "/").casefold().split("/")
        if "requires" in parts or parts[-1].removesuffix(".exe") in {"adb", "ffmpeg", "ffprobe", "k6"}:
            raise ValueError(f"Unexpected bundled tool in service archive: {name}")


def seal_macos_service(bundle: Path) -> None:
    """让应用签名覆盖资源内容，避免普通 ZIP 丢失嵌套数据文件的签名扩展属性。"""
    contents = bundle / "Contents"
    commands = contents / "MacOS"
    payload = contents / "Resources/runtime"
    commands.rename(payload)
    commands.mkdir()
    entry = commands / service.APP_NAME
    shutil.copyfile(ROOT / "sidecars/helix/launch.sh", entry)
    entry.chmod(0o755)
    # 原程序曾作为应用主入口签名，迁移后独立签名。启动脚本通过 exec 保留原进程号。
    for path in (payload / service.APP_NAME, bundle):
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", str(path)], check=True)


def verify_macos_service(root: Path, source: zipfile.ZipFile, artifact: Artifact) -> None:
    """复核解压后的服务运行程序与外层应用，禁止丢失可执行权限的归档。"""
    bundle = f"{service.APP_NAME}.app"
    native = f"{bundle}/Contents/Resources/runtime/{service.APP_NAME}"
    if native not in artifact.files or (source.getinfo(native).external_attr >> 16) & 0o111 != 0o111:
        raise ValueError("Missing macOS service executable or permissions")
    (root / native).chmod(0o755)
    if sys.platform == "darwin":
        for path in (root / native, root / bundle):
            subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep", str(path)], check=True)


def package(target: Target, folder: Path) -> None:
    """以固定顺序和时间戳归档，保留工具服务目录及执行权限。"""
    runtime = folder / "runtime"
    files = inventory(runtime)
    if target.name == service.APP_NAME:
        verify_service_contents(files)
    archive = folder / "package.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
        for name in files:
            path = runtime / name
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = (path.stat().st_mode & 0xFFFF) << 16
            with path.open("rb") as source, output.open(entry, "w") as stream:
                shutil.copyfileobj(source, stream, 1024**2)
    sha = digest(archive)
    artifact = Artifact(
        service=target.name, version=target.version, station=target.station, arch=target.platform.split("-")[1],
        filename=target.filename(sha), size=archive.stat().st_size, hash=sha, files=files,
    )
    archive.rename(folder / artifact.filename)
    (folder / "artifact.json").write_text(artifact.model_dump_json(indent=2) + "\n", encoding="utf-8")


def read_artifact(target: Target, folder: Path) -> Artifact:
    """读取受限大小的本地清单并核对其归属及归档文件名。"""
    manifest = folder / "artifact.json"
    if folder.is_symlink() or manifest.is_symlink() or manifest.stat().st_size > 16 * 1024**2:
        raise ValueError("Invalid runtime manifest path or size")
    desktop = target.name == "cua"
    mac = target.station == "darwin"
    model = SignedDesktopArtifact if desktop and mac else Artifact
    artifact = model.model_validate_json(manifest.read_bytes())
    if (artifact.service != target.name or artifact.version != target.version or artifact.station != target.station
            or artifact.arch != target.platform.split("-")[1] or artifact.filename != target.filename(artifact.hash)):
        raise ValueError("Runtime identity mismatch")
    return artifact


def validate(target: Target, folder: Path) -> Artifact:
    """复用安装器的解压边界，验证实际待上传字节及平台入口。"""
    artifact = read_artifact(target, folder)
    desktop = target.name == "cua"
    mac = target.station == "darwin"
    archive = folder / artifact.filename
    if not desktop:
        verify_service_contents(artifact.files)
    if (archive.is_symlink() or not 0 < artifact.size <= (256 * 1024**2 if desktop else 2 * 1024**3)
            or archive.stat().st_size != artifact.size or digest(archive) != artifact.hash):
        raise ValueError("Runtime archive size or hash mismatch")
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        Upgrade.safe_extract_zip(archive, root, max_files=5000 if desktop else 20000,
                                 max_bytes=512 * 1024**2 if desktop else 2 * 1024**3)
        if inventory(root) != artifact.files or any(p.suffix.lower() == ".pdb" for p in root.rglob("*")):
            raise ValueError("Runtime archive inventory mismatch")
        if not desktop:
            bundle = target.name + (".app" if mac else ".dist")
            executable = f"{bundle}/Contents/MacOS/{target.name}" if mac else f"{bundle}/{target.name}.exe"
            if executable not in artifact.files or any(not name.startswith(bundle + "/") for name in artifact.files):
                raise ValueError("Invalid service archive layout")
        archive_entry_mode = None
        if mac:
            entry = MACOS_DESKTOP_EXECUTABLE if desktop else f"{target.name}.app/Contents/MacOS/{target.name}"
            if entry not in artifact.files:
                raise ValueError("Missing macOS executable")
            with zipfile.ZipFile(archive) as source:
                archive_entry_mode = source.getinfo(entry).external_attr >> 16
                if archive_entry_mode & 0o111 != 0o111:
                    raise ValueError("Missing macOS executable permissions")
                (root / entry).chmod(0o755)
                if not desktop:
                    verify_macos_service(root, source, artifact)
            info = plistlib.loads((root / entry).parents[1].joinpath("Info.plist").read_bytes())
            if not isinstance(info, dict) or info.get("CFBundleShortVersionString") != target.version:
                raise ValueError("Bundle version mismatch")
            if info.get("CFBundleExecutable") != Path(entry).name:
                raise ValueError("Bundle executable mismatch")
            if desktop and info.get("CFBundleVersion") != target.version:
                raise ValueError("Desktop bundle version mismatch")
        if isinstance(artifact, SignedDesktopArtifact):
            identity = artifact.signature
            if identity != "-" and not identity.startswith("Developer ID Application:"):
                raise ValueError("Invalid signing identity")
            if artifact.notarized != (identity != "-"):
                raise ValueError("Invalid notarization status")
            bundle_path = root / "DesktopSidecar.app"
            if sys.platform == "darwin":
                subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(bundle_path)], check=True)
                if artifact.notarized:
                    subprocess.run(["xcrun", "stapler", "validate", str(bundle_path)], check=True)
        if desktop:
            desktop_runtime_files(root, platform=target.station, archive_entry_mode=archive_entry_mode)
    return artifact


def commit_build(target: Target, work: Path) -> None:
    """仅替换已识别的本地构建目录，切换失败时还原上一次构建。"""
    folder = target.folder
    if not folder.exists():
        work.rename(folder)
        return
    if folder.is_symlink() or folder.resolve() != folder.parent.resolve() / folder.name:
        raise FileExistsError(f"Refusing to replace {folder}")
    manifest = folder / "artifact.json"
    if not manifest.is_file() or manifest.is_symlink():
        raise FileExistsError(f"Unrecognized build directory: {folder}")
    previous = read_artifact(target, folder)
    allowed = {"runtime", "artifact.json", previous.filename}
    if any(entry.name not in allowed or entry.is_symlink() for entry in folder.iterdir()):
        raise FileExistsError(f"Unexpected files in {folder}")
    backup = folder.with_name(f".{folder.name}.previous")
    if backup.exists() or backup.is_symlink():
        raise FileExistsError(f"Check the previous build before retrying: {backup}")
    folder.rename(backup)
    try:
        work.rename(folder)
    except OSError:
        backup.rename(folder)
        raise
    shutil.rmtree(backup)


def build(target: Target, identity: str, notary_profile: str | None) -> Artifact:
    """在同卷暂存区构建，完成归档验收后才切换本地版本目录。"""
    folder = target.folder
    if folder.is_symlink():
        raise FileExistsError(f"Refusing to replace {folder}")
    folder.parent.mkdir(parents=True, exist_ok=True)
    environment = runtime_export.build_environment(os.environ)
    with tempfile.TemporaryDirectory(prefix=".build-", dir=folder.parent) as scratch:
        work = Path(scratch) / "release"
        runtime = work / "runtime"
        if target.name == "cua" and target.station == "darwin":
            command = [sys.executable, "sidecars/cua_macos/build.py", "--version", target.version,
                       "--output", str(work), "--identity", identity]
            if notary_profile:
                command.extend(["--notary-profile", notary_profile])
            subprocess.run(command, cwd=ROOT, env=environment, check=True)
        else:
            runtime.mkdir(parents=True)
            if target.name == "cua":
                command = ["dotnet", "publish", "DesktopSidecar.csproj", "-p:PublishProfile=Windows",
                           "-p:RestoreLockedMode=true", f"-p:Version={target.version}", "-o", str(runtime)]
                subprocess.run(command, cwd=ROOT / "sidecars/cua_windows", env=environment, check=True)
            else:
                subprocess.run(build_command(target.station, runtime), cwd=ROOT, env=environment, check=True)
                if target.station == "darwin":
                    staging = runtime / f"{target.name}.dist"
                    if staging.is_dir() and not any(staging.iterdir()):
                        staging.rmdir()
                    seal_macos_service(runtime / f"{target.name}.app")
            package(target, work)
        artifact = validate(target, work)
        commit_build(target, work)
    return artifact


def manifest_digest(artifact: Artifact) -> str:
    """按安装器规范对解压文件列表计算摘要。"""
    digest = hashlib.sha256()
    for name, file in sorted(artifact.files.items()):
        if any(ord(character) < 32 or 127 <= ord(character) <= 159 for character in name):
            raise ValueError("Invalid control character in runtime path")
        digest.update(f"{file.hash}  {name}\n".encode())
    return digest.hexdigest()


def main(argv: list[str]) -> None:
    """全部验收并导出后，仅在本地明确启用时上传同平台的两个组件。"""
    parser = argparse.ArgumentParser(
        prog="python build.py", allow_abbrev=False,
        usage="%(prog)s [runtimes | helix | cua] [options]",
        description="无参数打包正式客户端。runtimes 打包两个可选组件，仓库根 .env 启用 RUNTIME_R2_AUTO_UPLOAD=true 后自动上传。",
    )
    parser.add_argument("component", choices=(service.APP_NAME, "cua", "runtimes"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--export-only", action="store_true", help="用现有归档重新签发，不编译、不上传")
    mode.add_argument("--retry-upload", action="store_true", help="仅 runtimes 可用，复验已构建的归档并重试上传")
    parser.add_argument("--cua-version", default=CUA_VERSION, help="本次桌面组件版本")
    parser.add_argument("--identity", default="-")
    parser.add_argument("--notary-profile")
    args = parser.parse_args(argv)
    machines = {"darwin": {"arm64", "aarch64"}, "win32": {"amd64", "x86_64"}}
    station = sys.platform
    if platform.machine().lower() not in machines.get(station, set()):
        parser.error("Build on macOS ARM64 or Windows x64")
    reuse = args.export_only or args.retry_upload
    if args.retry_upload and args.component != "runtimes":
        parser.error("--retry-upload 只用于 runtimes")
    if (args.identity != "-" or args.notary_profile) and (
        reuse or args.component == service.APP_NAME or station != "darwin"
    ):
        parser.error("Signing options require a macOS desktop build")
    names = (service.APP_NAME, "cua") if args.component == "runtimes" else (args.component,)
    try:
        upload = None
        if args.component == "runtimes" and not args.export_only:
            upload = runtime_upload.read_config(ROOT / ".env")
        if args.retry_upload and upload is None:
            raise AppError("请先在 .env 中开启 RUNTIME_R2_AUTO_UPLOAD=true 并配置 R2 凭据")
        publisher = runtime_export.local_publisher(station, os.environ)
        assets = []
        for name in names:
            target = Target(name, station, args.cua_version if name == "cua" else service.APP_VERSION)
            artifact = validate(target, target.folder) if reuse else build(
                target, args.identity, args.notary_profile,
            )
            channel = Channel(publisher.base, name, TARGETS[station])
            entry = channel.entry(target.version, artifact.size, artifact.hash, manifest_digest(artifact))
            assets.append(runtime_export.prepare(publisher, channel, entry, target.folder / artifact.filename))
        batch = tuple(assets)
        folder = runtime_export.export(OUTPUT.parent / "r2", publisher, batch, manual=upload is None)
        if upload is not None:
            try:
                runtime_upload.publish(upload, folder, publisher, batch)
            except AppError:
                print(f"请核对上方各组件的发布进度，修复问题后可执行 python build.py runtimes "
                      f"--retry-upload --cua-version {args.cua_version}", flush=True)
                raise
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        raise AppError(f"运行库打包失败 {error}") from error


if __name__ == '__main__':
    pass
