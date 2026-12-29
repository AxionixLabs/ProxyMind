# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""可选运行库的本机构建、归档验收与显式发布入口。"""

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

from infrastructure.sidecars.assets import (
    MACOS_DESKTOP_EXECUTABLE,
    desktop_runtime_files,
)
from infrastructure.update.runtime import Upgrade
from sidecars.helix.compile import build_command
from sidecars.helix.utilities import const as service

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
        """返回对象存储和本地共用的平台目录。"""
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


def commit_build(target: Target, work: Path, *, replace_existing: bool) -> None:
    """仅替换已识别的本地构建目录，切换失败时还原上一次构建。"""
    folder = target.folder
    if not folder.exists():
        work.rename(folder)
        return
    if not replace_existing or folder.is_symlink() or folder.resolve() != folder.parent.resolve() / folder.name:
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


def build(target: Target, identity: str, notary_profile: str | None, *, replace_existing: bool = True) -> Artifact:
    """在同卷暂存区构建，完成归档验收后才切换本地版本目录。"""
    folder = target.folder
    if folder.is_symlink() or (not replace_existing and folder.exists()):
        raise FileExistsError(f"{folder} already exists. Use --upload-only or select a new version.")
    folder.parent.mkdir(parents=True, exist_ok=True)
    environment = {
        k: v for k, v in os.environ.items()
        if not k.upper().startswith(("PUBLIC_RUNTIME_", "RUNTIME_R2_", "SKY_R2_", "NPM_TOKEN", "NODE_AUTH_TOKEN"))
    }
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
                staging = runtime / f"{target.name}.dist"
                if target.station == "darwin" and staging.is_dir() and not any(staging.iterdir()):
                    staging.rmdir()
            package(target, work)
        artifact = validate(target, work)
        commit_build(target, work, replace_existing=replace_existing)
    return artifact


def main() -> None:
    """只在显式请求上传时加载发布依赖和专用凭据。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("component", choices=(service.APP_NAME, "cua", "runtimes"))
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--upload", action="store_true", help="Build and publish validated artifacts")
    actions.add_argument("--upload-only", action="store_true", help="Validate and publish existing artifacts")
    parser.add_argument("--station", choices=tuple(PLATFORMS), default=sys.platform)
    parser.add_argument("--cua-version", default=CUA_VERSION, help=f"Desktop version (default {CUA_VERSION})")
    parser.add_argument("--helix-version", default=service.APP_VERSION, help="Existing version for --upload-only")
    parser.add_argument("--identity", default="-")
    parser.add_argument("--notary-profile")
    args = parser.parse_args()
    if not args.upload_only:
        machines = {"darwin": {"arm64", "aarch64"}, "win32": {"amd64", "x86_64"}}
        if args.station != sys.platform or platform.machine().lower() not in machines.get(sys.platform, set()):
            parser.error("Build on macOS ARM64 or Windows x64, or use --upload-only --station")
        if args.helix_version != service.APP_VERSION:
            parser.error("The tool service build version is defined in sidecars/helix/utilities/const.py")
    if (args.identity != "-" or args.notary_profile) and (
        args.upload_only or args.component == service.APP_NAME or args.station != "darwin"
    ):
        parser.error("Signing options require a macOS desktop build")
    names = (service.APP_NAME, "cua") if args.component == "runtimes" else (args.component,)
    if args.station not in PLATFORMS:
        parser.error("Select --station win32 or darwin for an existing release")
    targets = [Target(name, args.station, args.cua_version if name == "cua" else args.helix_version) for name in names]
    if args.upload:
        for target in targets:
            if target.folder.exists():
                parser.error(f"{target.folder} already exists. Use --upload-only or select a new version.")
    releases: list[tuple[Target, Artifact]] = []
    for target in targets:
        artifact = validate(target, target.folder) if args.upload_only else build(
            target, args.identity, args.notary_profile, replace_existing=not args.upload,
        )
        releases.append((target, artifact))
        print(target.folder / artifact.filename, flush=True)
    if args.upload or args.upload_only:
        from tools.runtime_storage import publish

        publish(releases)


if __name__ == '__main__':
    pass
