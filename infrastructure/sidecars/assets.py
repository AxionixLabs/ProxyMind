# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""校验构建阶段收集的运行资产，不包含原生源码和构建中间目录。"""

import plistlib
import stat
import struct
from pathlib import Path

MACOS_DESKTOP_BUNDLE_ID = "com.axionixlabs.desktop-sidecar"
MACOS_DESKTOP_EXECUTABLE = "DesktopSidecar.app/Contents/MacOS/desktop-sidecar"
WINDOWS_DESKTOP_EXECUTABLE = "desktop-sidecar.exe"
WINDOWS_DESKTOP_LIBRARIES = (
    "BlocksRuntime.dll", "dispatch.dll", "Foundation.dll", "FoundationEssentials.dll",
    "FoundationInternationalization.dll", "_FoundationICU.dll", "swiftCore.dll", "swiftCRT.dll",
    "swiftDispatch.dll", "swiftWinSDK.dll", "swift_Concurrency.dll", "swift_RegexParser.dll",
    "swift_StringProcessing.dll", "msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll",
)
WINDOWS_DESKTOP_NOTICES = ("LICENSE.md", "SOURCE.txt", "SkyComputer-source.zip")


def _macos_runtime_files(published: Path, archive_entry_mode: int | None) -> tuple[Path, ...]:
    """检查 ARM64 Mach-O、部署版本与完整 bundle，拒绝外部链接依赖。"""
    bundle = published / "DesktopSidecar.app"
    executable = published / MACOS_DESKTOP_EXECUTABLE
    with (bundle / "Contents/Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    expected: dict[str, str | bool] = {
        "CFBundleIdentifier": MACOS_DESKTOP_BUNDLE_ID, "CFBundleExecutable": "desktop-sidecar",
        "CFBundlePackageType": "APPL", "LSMinimumSystemVersion": "14.2", "LSUIElement": True,
    }
    if not isinstance(info, dict) or any(type(info.get(name)) is not type(value) or info.get(name) != value
                                         for name, value in expected.items()):
        raise ValueError("CUA bundle identity or deployment metadata is invalid")
    with executable.open("rb") as stream:
        header = stream.read(32)
        if len(header) != 32:
            raise ValueError("CUA Mach-O header is missing")
        magic, cpu, _, kind, count, size, _, _ = struct.unpack("<8I", header)
        if magic != 0xFEEDFACF or cpu != 0x0100000C or kind != 2:
            raise ValueError("CUA requires a native ARM64 Mach-O executable")
        if size > 1024**2 or count > 4096:
            raise ValueError("CUA Mach-O load commands exceed the limit")
        commands = stream.read(size)
    offset = 0
    deployment = False
    for _ in range(count):
        if offset + 8 > len(commands):
            raise ValueError("CUA Mach-O load commands are truncated")
        command, length = struct.unpack_from("<2I", commands, offset)
        if length < 8 or offset + length > len(commands):
            raise ValueError("CUA Mach-O load command is invalid")
        if command == 0x32 and length >= 24:
            platform, minimum = struct.unpack_from("<2I", commands, offset + 8)
            deployment = platform == 1 and minimum == 0x000E0200
        if command in {0xC, 0x18 | 0x80000000, 0x1F | 0x80000000}:
            if length < 24:
                raise ValueError("CUA Mach-O library command is invalid")
            name_offset = struct.unpack_from("<I", commands, offset + 8)[0]
            if not 24 <= name_offset < length:
                raise ValueError("CUA Mach-O library name is invalid")
            name = commands[offset + name_offset:offset + length].split(b"\0", 1)[0]
            if not name.startswith((b"/usr/lib/", b"/System/Library/")):
                raise ValueError("CUA must not depend on a developer's local libraries")
        offset += length
    if offset != size or len(commands) != size or not deployment:
        raise ValueError("CUA requires the macOS 14.2 deployment target")
    files: list[Path] = []
    for path in sorted(published.rglob("*")):
        if path.is_symlink() or not path.resolve().is_relative_to(published.resolve()):
            raise ValueError(f"Runtime asset escapes its published directory: {path}")
        if path == published / ".installed.json":
            continue
        if path != bundle and not path.is_relative_to(bundle):
            raise ValueError(f"Unexpected file outside CUA bundle: {path}")
        if path.is_file():
            files.append(path)
    if not (bundle / "Contents/_CodeSignature/CodeResources").is_file():
        raise ValueError("CUA bundle signature inventory is missing")
    # 跨平台发布读取 ZIP 原始执行位，安装与缓存检查始终读取磁盘权限。
    mode = executable.stat().st_mode if archive_entry_mode is None else archive_entry_mode
    if mode & 0o111 != 0o111:
        raise ValueError("CUA macOS executable permissions are missing")
    return tuple(files)


def _check_windows_image(path: Path) -> None:
    """只接受本机 x64 PE32+ 程序和 DLL，拒绝架构错配、托管入口和截断的文件。"""
    with path.open("rb") as stream:
        header = stream.read(64)
        offset = int.from_bytes(header[60:], "little")
        if header[:2] != b"MZ" or not 64 <= offset <= 1024 * 1024:
            raise ValueError(f"Invalid DOS header in {path.name}")
        stream.seek(offset)
        pe = stream.read(264)
    if len(pe) != 264 or pe[:4] != b"PE\0\0":
        raise ValueError(f"Invalid PE header in {path.name}")
    machine, sections = struct.unpack_from("<HH", pe, 4)
    size, flags, magic = struct.unpack_from("<HHH", pe, 20)
    if (machine != 0x8664 or magic != 0x20B or size != 240 or not 1 <= sections <= 96
            or not flags & 2 or bool(flags & 0x2000) != (path.suffix == ".dll")
            or offset + len(pe) + sections * 40 > path.stat().st_size or any(pe[248:256])):
        raise ValueError(f"Expected a native Windows x64 image: {path.name}")


def _windows_runtime_files(published: Path) -> tuple[Path, ...]:
    """固定 Swift 和 VC 运行库清单，禁止利用程序所在目录旁加载未发布的 DLL。"""
    expected = {WINDOWS_DESKTOP_EXECUTABLE, *WINDOWS_DESKTOP_LIBRARIES, *WINDOWS_DESKTOP_NOTICES}
    if published.is_symlink() or getattr(published.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("Unexpected Windows desktop runtime link")
    files: list[Path] = []
    for path in sorted(published.iterdir()):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or not info.st_size
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Invalid desktop runtime file: {path.name}")
        if path.name == ".installed.json":
            continue
        if path.name not in expected:
            raise ValueError(f"Unexpected Windows desktop runtime file: {path.name}")
        expected.remove(path.name)
        if path.name not in WINDOWS_DESKTOP_NOTICES:
            _check_windows_image(path)
        files.append(path)
    if expected:
        raise ValueError("Missing Windows desktop runtime files: " + ", ".join(sorted(expected)))
    return tuple(files)


def desktop_runtime_files(
    published: Path, *, platform: str = "win32", archive_entry_mode: int | None = None,
) -> tuple[Path, ...]:
    """构建、归档复验与安装共用同一份平台资产约束。"""
    if platform == "darwin":
        return _macos_runtime_files(published, archive_entry_mode)
    if platform == "win32":
        return _windows_runtime_files(published)
    raise ValueError(f"Unsupported CUA runtime platform: {platform}")


if __name__ == '__main__':
    pass
