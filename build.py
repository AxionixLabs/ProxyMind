# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import argparse
import asyncio
import errno
import hashlib
import importlib.metadata
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import typing
from pathlib import Path

from rich.console import Console
from rich.progress import (
    BarColumn,
    TimeElapsedColumn,
    Progress,
    SpinnerColumn,
    TextColumn
)
from rich.text import Text

from infrastructure.config.paths import SOURCE_ENTRY_NAME
from infrastructure.errors import AppError
from infrastructure.platform.macos_security import remove_macos_quarantine_tree
from infrastructure.platform.shell_tools import SHELL_TOOL_LAYOUT
from infrastructure.platform.terminal import Terminal
from metadata import const

nuitka_version = "2.8.9"  # 编译器版本

CONSOLE = Console()

RENAME_RETRY_ATTEMPTS = 12
RENAME_RETRY_DELAY_SEC = 0.25

RENAME_RETRY_ERRNOS = frozenset({
    errno.EACCES,
    errno.EPERM,
    errno.EBUSY
})


def compile_log(value: typing.Any) -> None:
    """输出一条构建日志。"""
    message = Text(f"{'INFO': <8} | {value}", style="bold #ADD8E6")
    CONSOLE.print(const.PRINT_HEAD, message)


def show_build_result(state: str, color: str) -> None:
    """显示带边框的构建结果。"""
    result = textwrap.dedent(f"""\
        [bold {color}]
        ╭────────────────────────────────────────╮
        │             {const.APP_DESC} Task {state}             │
        ╰────────────────────────────────────────╯
    """)
    CONSOLE.print(result)


async def check_architecture(ops: str) -> None:
    """
    仅在 Windows 下检测 Python 是否为 64 位。
    """
    if ops != "win32":
        return None

    is_64bit = sys.maxsize > 2 ** 32
    python_version = sys.version.split()[0]

    compile_log(f"<Python> {python_version} ({'64-bit' if is_64bit else '32-bit'})")

    if is_64bit:
        return compile_log(f"✅ 当前 Python 是 64 位，符合 {const.APP_DESC} 打包要求。")

    raise AppError(f"❌ 当前为 32 位 Python，建议更换为 64 位版本。")


async def find_site_packages() -> Path:
    """
    自动查找当前虚拟环境中的 `site-packages` 路径。
    """
    base_venv, base_libs, base_site = Path(sys.prefix), "lib", "site-packages"

    for lib_path in base_venv.iterdir():
        if base_libs in lib_path.name.lower():
            for sub in lib_path.iterdir():
                if base_site in sub.name.lower():
                    return sub.resolve()
                elif sub.name.lower().startswith("python"):
                    return (sub / base_site).resolve()

    raise AppError(f"[!] Site packages path not found in virtual environment")


async def find_vcvars64() -> str:
    """
    查找 vcvars64.bat 的完整路径，用于配置 MSVC 构建环境。
    """
    vswhere = Path(r"C:\Program Files (x86)", "Microsoft Visual Studio", "Installer", "vswhere.exe")
    if not vswhere.exists():
        raise AppError("未找到 vswhere.exe -> 请安装 Visual Studio Build Tools")

    cmd = [
        str(vswhere), "-latest", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
        "-products", "*", "-property", "installationPath"
    ]

    find_result = await Terminal.cmd_line(cmd)

    vcvars = Path(find_result.strip()) / "VC" / "Auxiliary" / "Build" / "vcvars64.bat"

    if not vcvars.exists():
        raise AppError(f"找不到 vcvars64.bat -> {vcvars}")

    return str(vcvars)


async def find_dumpbin() -> str:
    """
    查找最新 MSVC 工具链中的 dumpbin.exe 路径。
    """
    vswhere = Path(r"C:\Program Files (x86)", "Microsoft Visual Studio", "Installer", "vswhere.exe")
    if not vswhere.exists():
        raise AppError("未找到 vswhere.exe -> 请安装 Visual Studio Build Tools")

    cmd = [
        str(vswhere), "-latest", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
        "-products", "*", "-property", "installationPath"
    ]

    find_result = await Terminal.cmd_line(cmd)

    if not (tools_dir := Path(find_result.strip()) / "VC" / "Tools" / "MSVC").exists():
        raise AppError("找不到 MSVC 工具目录 -> VC/Tools/MSVC")

    if not (version_dirs := [d for d in tools_dir.iterdir() if d.is_dir()]):
        raise AppError("未检测到任何 VC 工具版本目录")

    if not (dumpbin := sorted(version_dirs)[-1] / "bin" / "Hostx64" / "x64" / "dumpbin.exe").exists():
        raise AppError(f"找不到 dumpbin.exe -> {dumpbin}")

    return str(dumpbin)


async def _rename_path_with_retry(src: Path, dst: Path) -> None:
    """在路径暂时不可写时按有限退避策略重试重命名。"""
    last_error: OSError | None = None

    for attempt in range(1, RENAME_RETRY_ATTEMPTS + 1):
        try:
            await asyncio.to_thread(src.rename, dst)
            return None
        except OSError as error:
            last_error = error
            retryable = (
                isinstance(error, PermissionError)
                or error.errno in RENAME_RETRY_ERRNOS
            )
            if not retryable or attempt >= RENAME_RETRY_ATTEMPTS:
                break

            delay = min(RENAME_RETRY_DELAY_SEC * attempt, 1.0)

            compile_log(
                f"[!] 路径暂时被占用，{delay:.2f}s 后重试 "
                f"({attempt}/{RENAME_RETRY_ATTEMPTS - 1})"
            )
            await asyncio.sleep(delay)

    detail = str(last_error or "permission denied")

    raise AppError(
        f"无法重命名 {src} -> {dst}: {detail}。"
        "请确认父目录可写，且路径未被占用后重试。"
    ) from last_error


async def rename_sensitive(src: Path, dst: Path) -> None:
    """通过临时路径完成可重试且可回滚的目录重命名。"""
    if not src.exists():
        raise AppError(f"待重命名路径不存在: {src}")
    if os.path.lexists(dst):
        try:
            same_entry = os.path.samestat(src.lstat(), dst.lstat())
        except OSError as error:
            raise AppError(
                f"无法确认重命名目标是否冲突: {src} -> {dst}: {error}"
            ) from error

        if not same_entry:
            raise AppError(f"目标路径已存在: {dst}")

    timestamp = time.strftime("%Y%m%d%H%M%S")
    nonce = time.time_ns() % 1_000_000_000
    temporary = src.with_name(f"__temp_{timestamp}_{nonce:09d}__")
    if os.path.lexists(temporary):
        raise AppError(f"临时重命名路径已存在: {temporary}")

    compile_log(f"[✓] 生成临时目录 {temporary.name}")

    await _rename_path_with_retry(src, temporary)
    compile_log(f"[✓] Rename completed {src.name} → {temporary.name}")

    try:
        if os.path.lexists(dst):
            raise AppError(f"目标路径已存在: {dst}")
        await _rename_path_with_retry(temporary, dst)
    except BaseException:
        try:
            await _rename_path_with_retry(temporary, src)
            compile_log(f"[!] Rename rolled back {temporary.name} → {src.name}")
        except BaseException as rollback_error:
            compile_log(f"[✗] Rename rollback failed: {rollback_error}")
        raise

    compile_log(f"[✓] Rename completed {temporary.name} → {dst.name}")


async def sweep_cache_tree(target: Path) -> None:
    """
    清理指定路径下所有名为 `*build` 的缓存目录。
    """
    compile_log(f"[!] 准备清理删除缓存目录 {target.as_posix()}")

    caches = [
        cache for cache in target.iterdir() if cache.is_dir() and cache.name.lower().endswith("build")
    ]

    if not caches:
        return compile_log(f"[!] 未发现 *.build 跳过清理")

    for cache in await asyncio.gather(
        *(asyncio.to_thread(shutil.rmtree, cache, ignore_errors=True)
          for cache in caches), return_exceptions=True
    ):
        if isinstance(cache, Exception):
            compile_log(f"[✗] 无法清理 {cache}")
        else:
            compile_log(f"[✓] 构建缓存已清理 {cache}")


async def rename_so_files(ops: str, target: Path) -> None:
    """
    将 Darwin 系统下编译生成的 *.cpython-XXX-darwin.so 文件统一重命名为 *.so。
    """
    if ops != "darwin":
        return None

    compile_log(f"[!] 将目录中所有形如 xxx.cpython-XXX-darwin.so 的文件重命名为 xxx.so")

    pattern = re.compile(r"^(.*)\.cpython-\d{3}-darwin\.so$")

    for file in target.rglob("*.so"):
        if match := pattern.match(file.name):
            destination = file.with_name(new_name := f"{match.group(1)}.so")
            if os.path.lexists(destination):
                raise AppError(f"目标路径已存在: {destination}")
            await _rename_path_with_retry(file, destination)
            compile_log(f"[✓] Renamed {file.name} → {new_name}")


async def prepare_macos_bundle_assets(
    ops: str,
    bundle: Path,
    executables: tuple[Path, ...],
) -> None:
    """清理 macOS 构建产物的隔离属性并规范化入口权限。"""
    if ops != "darwin":
        return None

    if not bundle.is_dir():
        raise AppError(f"macOS 应用目录不存在: {bundle}")

    missing = tuple(path for path in executables if not path.is_file())
    if missing:
        detail = ", ".join(str(path) for path in missing)
        raise AppError(f"macOS 可执行文件缺失: {detail}")

    try:
        await asyncio.to_thread(
            remove_macos_quarantine_tree,
            bundle,
        )
        await asyncio.gather(*(
            asyncio.to_thread(path.chmod, 0o755)
            for path in executables
        ))
    except OSError as error:
        raise AppError(
            f"无法规范化 macOS 应用资源 {bundle}: {error}"
        ) from error

    compile_log(
        f"[✓] macOS assets normalized: quarantine=removed, "
        f"executables={len(executables)}"
    )


async def edit_plist_fields(ops: str, app: Path, updates: dict[str, str]) -> None:
    """
    编辑 macOS 应用的 Info.plist 文件字段。
    """
    if ops != "darwin":
        return None

    if not (plist := app / "Contents" / "Info.plist").exists():
        raise AppError(f"未找到 Info.plist 文件: {plist}")

    # 读取原始 plist
    with plist.open("rb") as f:
        plist_data = plistlib.load(f)

    # 显示原始值
    compile_log(f"正在修改 Info.plist: {plist}")
    for key, new_value in updates.items():
        old_value = plist_data.get(key, "<未定义>")
        compile_log(f" - {key}: {old_value}  ->  {new_value}")
        plist_data[key] = new_value

    # 写入修改后的内容
    with plist.open("wb") as f:
        plistlib.dump(plist_data, f)

    compile_log(f"修改完成，已写入 Info.plist")


async def report_binary_info(command: list[str]) -> None:
    """输出构建产物的二进制格式和架构信息。"""
    binary = Path(command[-1])
    if not binary.exists():
        raise AppError(f"未找到待检查的二进制文件: {binary}")

    compile_log(f"[!] Binary information -> {binary}")
    if not (result := await Terminal.cmd_line(command)):
        raise AppError(f"二进制信息命令未返回内容: {binary}")
    compile_log(result)


def macos_bundle_executables(
    target: Path,
    launcher: Path,
) -> tuple[Path, ...]:
    """返回 macOS 应用中必须具备执行权限的固定入口。"""
    supports = target / const.SCHEMATIC / const.SUPPORTS / "macos"
    shell_tools = tuple(
        supports / folder_name / command_name
        for folder_name, command_name in SHELL_TOOL_LAYOUT.values()
    )

    return (
        target / const.APP_NAME,
        target / launcher.name,
        *((target / "zyra",) if (target / "zyra").is_file() else ()),
        *shell_tools,
        supports / "ast-grep" / "sg",
        target / const.SCHEMATIC / const.KERNEL / "macos" / "eidos-server",
    )


class KernelFile(typing.NamedTuple):
    size: int
    sha256: str


class KernelManifest(typing.NamedTuple):
    version: str
    files: dict[str, KernelFile]

    @property
    def wheel(self) -> str:
        """仅选择与本次交付内核同版本的 SDK。"""
        return f"agent_runtime_sdk-{self.version}-py3-none-any.whl"


def kernel_assets(ops: str) -> dict[str, str]:
    """列出交付包中属于当前平台且需要随客户端发行的文件。"""
    platform = {"darwin": "macos-arm64", "win32": "win-x64"}.get(ops)
    if platform is None:
        raise AppError("Unsupported distribution platform")
    return {
        **{f"{platform}/{name}": name for name in kernel_programs(ops)},
        "LICENSE": "kernel.LICENSE",
        "NOTICE": "kernel.NOTICE",
    }


def parse_kernel_manifest(manifest: bytes) -> KernelManifest:
    """校验交付清单，提交号用于追溯，版本用于选择配套 SDK。"""
    try:
        index = json.loads(manifest)
    except (ValueError, UnicodeError) as error:
        raise AppError("Invalid runtime manifest") from error
    if not isinstance(index, dict) or not isinstance(index.get("files"), dict):
        raise AppError("Invalid runtime manifest")
    if type(index.get("protocolVersion")) is not int or index["protocolVersion"] != 1:
        raise AppError("Unsupported runtime protocol")
    version = index.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise AppError("Invalid runtime version")
    revision = index.get("revision")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise AppError("Invalid runtime revision")
    files = {}
    for name, spec in index["files"].items():
        if not isinstance(spec, dict):
            raise AppError(f"Invalid runtime manifest entry {name}")
        size, digest = spec.get("bytes"), spec.get("sha256")
        if type(size) is not int or size <= 0 or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise AppError(f"Invalid runtime manifest entry {name}")
        files[name] = KernelFile(size, digest)
    bundle = KernelManifest(version, files)
    if "sdk/" + bundle.wheel not in files:
        raise AppError(f"Missing agent-runtime-sdk wheel for {version}")
    return bundle


def verify_kernel_files(bundle: KernelManifest, directory: Path, assets: dict[str, str]) -> None:
    """按交付清单核对实际将使用的文件。"""
    for name, destination in assets.items():
        entry = directory / destination
        spec = bundle.files.get(name)
        if spec is None or not entry.is_file() or entry.is_symlink() or entry.parent.is_symlink():
            raise AppError(f"Invalid local runtime asset {name}")
        with entry.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if entry.stat().st_size != spec.size or digest != spec.sha256:
            raise AppError(f"Runtime integrity check failed for {name}")


def install_kernel(source: Path, checksum: str, target: Path) -> None:
    """从已核对清单摘要的本地交付包安装内核及配套 SDK。"""
    manifest = (source / "manifest.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != checksum.lower():
        raise AppError("Runtime manifest checksum mismatch")
    install_kernel_bundle(source, manifest, target)


def install_kernel_bundle(source: Path, manifest: bytes, target: Path) -> None:
    """先核对暂存副本，再安装配套 SDK 并替换平台文件。"""
    bundle = parse_kernel_manifest(manifest)
    wheel = bundle.wheel
    assets = kernel_assets(sys.platform)
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        stage = Path(temporary)
        staged = {**assets, "sdk/" + wheel: wheel}
        for name, destination in staged.items():
            entry = source / name
            if not entry.is_file() or entry.is_symlink() or entry.parent.is_symlink():
                raise AppError(f"Invalid local runtime asset {name}")
            shutil.copyfile(entry, stage / destination)
        verify_kernel_files(bundle, stage, staged)
        (stage / "manifest.json").write_bytes(manifest)
        subprocess.run([
            sys.executable, "-m", "pip", "install", "--no-index", "--no-deps",
            "--force-reinstall", str(stage / wheel),
        ], check=True)
        for name in kernel_programs(sys.platform):
            (stage / name).chmod(0o755)
        for name in (*assets.values(), "manifest.json"):
            (stage / name).replace(target / name)


def kernel_programs(ops: str) -> tuple[str, ...]:
    """返回目标平台所需的原生程序。"""
    if ops == "win32":
        return "eidos-server.exe", "agent-command-runner.exe", "agent-windows-sandbox-setup.exe"
    return ("eidos-server",)


def validate_kernel_assets(ops: str, kernel: Path) -> None:
    """验证私有内核与 Python 宿主 SDK，缺失时禁止生成不可用的客户端。"""
    for name in kernel_programs(ops):
        executable = kernel / name
        if not executable.is_file() or executable.is_symlink() or not executable.stat().st_size:
            raise AppError(f"Missing local runtime asset: {executable}")
    manifest = kernel / "manifest.json"
    if not manifest.is_file() or manifest.is_symlink():
        raise AppError(f"Install the kernel bundle before building: {manifest}")
    bundle = parse_kernel_manifest(manifest.read_bytes())
    verify_kernel_files(bundle, kernel, kernel_assets(ops))
    wheel_hash = bundle.files["sdk/" + bundle.wheel].sha256
    try:
        sdk = importlib.metadata.distribution("agent-runtime-sdk")
    except importlib.metadata.PackageNotFoundError as exc:
        raise AppError("Install the local agent-runtime-sdk wheel before building") from exc
    if sdk.version != bundle.version:
        raise AppError(f"Expected agent-runtime-sdk {bundle.version}")
    try:
        origin = json.loads(sdk.read_text("direct_url.json") or "{}")
    except ValueError as error:
        raise AppError("Invalid agent-runtime-sdk installation metadata") from error
    archive = origin.get("archive_info") if isinstance(origin, dict) else None
    hashes = archive.get("hashes") if isinstance(archive, dict) else None
    if not isinstance(hashes, dict) or hashes.get("sha256") != wheel_hash:
        raise AppError("Installed agent-runtime-sdk wheel does not match the kernel manifest")


def prepare_kernel(root: Path) -> None:
    """优先同步同级仓库的可信交付包，缺少清单时允许离线复用已验证的安装。"""
    ops = sys.platform
    assets = kernel_assets(ops)
    target = root / const.SCHEMATIC / const.KERNEL / ("windows" if ops == "win32" else "macos")
    if target.resolve() != target:
        raise AppError(f"自动安装不接受重定向的内核目录 {target}")
    source = root.parent / "Eidos" / "dist"
    manifest = source / "manifest.json"
    if source.parent.is_symlink() or source.is_symlink() or manifest.is_symlink():
        raise AppError(f"自动安装不接受符号链接，请将交付包解压到实际目录 {source}")
    if not manifest.exists():
        try:
            validate_kernel_assets(ops, target)
        except AppError as error:
            raise AppError(
                f"未找到 {manifest}，本机内核也不可用。请先构建或解压 Eidos 宿主交付包到 {source}，"
                f"或执行 python build.py kernel <目录> --sha256 <清单摘要>。{error}"
            ) from error
        compile_log(f"未找到 {manifest}，复用已校验的本机内核 {target}")
        return
    if not manifest.is_file():
        raise AppError(f"Invalid runtime manifest: {manifest}")
    data = manifest.read_bytes()
    installed = target / "manifest.json"
    if installed.is_file() and not installed.is_symlink() and installed.read_bytes() == data:
        bundle = parse_kernel_manifest(data)
        files = [*assets, "sdk/" + bundle.wheel]
        verify_kernel_files(bundle, source, {name: name for name in files})
        try:
            validate_kernel_assets(ops, target)
        except AppError as error:
            compile_log(f"本机内核或 SDK 需要重新安装 {error}")
        else:
            compile_log(f"内核及 SDK 已与 {source} 一致")
            return
    compile_log(f"从 {source} 安装内核及 SDK，清单 SHA-256 {hashlib.sha256(data).hexdigest()}")
    install_kernel_bundle(source, data, target)
    validate_kernel_assets(ops, target)


def write_windows_installer(root: Path) -> None:
    """生成与当前可执行文件一致的安装包定义和向导正文。"""
    target = root / "build" / "installer"
    target.mkdir(parents=True, exist_ok=True)
    fields = {
        "MyAppName": const.APP_DESC,
        "MyAppVersion": const.APP_VERSION,
        "MyAppPublisher": const.PUBLISHER,
        "MyAppCopyright": const.COPYRIGHT,
        "MyAppURL": const.APP_URL,
        "MyEngineName": const.WINDOWS_ENGINE,
        "MyAppExeName": f"{const.APP_NAME}.exe",
        "MyAppBatName": f"{const.APP_NAME}.bat",
        "MyAppIcon": const.WINDOWS_ICON.replace("/", "\\"),
    }
    definitions = "".join(
        f'#define {key} "{value}"\n' for key, value in fields.items()
    )
    (target / "product.iss").write_text(definitions, encoding="utf-8-sig")
    documents = root / const.SCHEMATIC / "resources" / "documents"
    for stage in ("before", "after"):
        filename = f"app_{stage}.txt"
        source = (documents / filename).read_text(encoding="utf-8-sig")
        (target / filename).write_text(
            source.format(name=const.APP_DESC, name_zh=const.APP_CN, url=const.APP_URL, command=const.APP_NAME),
            encoding="utf-8-sig",
        )


async def packaging() -> tuple[
    str,
    Path,
    Path,
    Path,
    tuple[Path, Path],
    list[str],
    tuple[Path, Path],
    list[str],
    str
]:
    """
    构建独立应用的打包编译命令与目录结构信息。
    """
    try:
        import nuitka
    except ImportError as error:
        raise AppError(f"Use Nuitka {nuitka_version} for stable builds") from error
    prepare_kernel(Path(__file__).resolve().parent)
    if (app := Path("artifacts/client")).exists():
        shutil.rmtree(app)
    app.mkdir(parents=True, exist_ok=True)

    site_packages = await find_site_packages()

    launcher_root = app.parent.parent / const.SCHEMATIC / "resources" / "automation"

    compile_cmd = [exe := sys.executable, "-m", "nuitka"]

    if (ops := sys.platform) == "win32":
        await check_architecture(ops)
        _, dumpbin = await asyncio.gather(find_vcvars64(), find_dumpbin())

        target = app / f"{const.APP_NAME}.dist"
        rename = target, app / const.WINDOWS_ENGINE

        compile_cmd += [
            f"--mode=standalone",
            f"--product-name={const.APP_DESC}",
            f"--product-version={const.APP_VERSION}",
            f"--windows-icon-from-ico={const.WINDOWS_ICON}",
        ]

        launch = launcher_root / "launch.bat", target.parent / f"{const.APP_NAME}.bat"
        binary_file = rename[1] / f"{const.APP_NAME}.exe"
        arch_info = [dumpbin, "/headers", f"{str(Path(__file__).parent / binary_file)}"]

        support = "windows"

    elif ops == "darwin":
        target = app / f"{const.APP_NAME}.app" / f"Contents" / f"MacOS"
        rename = target.parent.parent, app / f"{const.APP_DESC}.app"

        compile_cmd += [
            f"--macos-create-app-bundle",
            f"--macos-app-name={const.APP_DESC}",
            f"--macos-signed-app-name={const.MACOS_BUNDLE_ID}",
            f"--macos-app-version={const.APP_VERSION}",
            f"--macos-app-icon={const.MACOS_ICON}",
        ]

        launch = launcher_root / "launch.sh", target / f"{const.APP_NAME}.sh"
        binary_file = rename[1] / "Contents" / "MacOS" / const.APP_NAME
        arch_info = ["file", f"{str(Path(__file__).parent / binary_file)}"]

        support = "macos"

    else:
        raise AppError(f"Unsupported platforms {ops}")

    compile_cmd += [
        f"--company-name={const.PUBLISHER}",
        f"--copyright={const.COPYRIGHT}"
    ]

    compile_cmd += [
        f"--assume-yes-for-downloads", f"--show-progress", f"--show-memory",
        f"--include-package=pygments",
        "--include-package=agent_runtime",
        "--include-distribution-metadata=agent-runtime-sdk",
        f"--include-data-dir=infrastructure/services/configuration_host/assets=web",
        f"--output-folder-name={const.APP_NAME}",
        f"--output-filename={const.APP_NAME}",
        f"--output-dir={app}", SOURCE_ENTRY_NAME,
    ]

    compile_log(f"system={ops}")
    compile_log(f"folder={app}")
    compile_log(f"packet={site_packages}")
    compile_log(f"target={target}")
    compile_log(f"rename={' -> '.join(str(path) for path in rename)}")
    compile_log(f"launch={' -> '.join(str(path) for path in launch)}")

    writer = await Terminal.cmd_line([exe, "-m", "pip", "show", compile_cmd[2]])
    if ver := re.search(r"(?<=Version:\s).*", writer):
        if ver.group().strip() != nuitka_version:
            raise AppError(f"Use Nuitka {nuitka_version} for stable builds")
        compile_log(f"writer={writer}")

    return ops, app, site_packages, target, rename, compile_cmd, launch, arch_info, support


def installer_dependency(ops: str, target: Path, configured: str | None) -> list[tuple[Path, Path]]:
    """仅分发构建环境显式指定的安装器，不在工作区搜索可执行文件。"""
    if not configured:
        return []
    source = Path(configured)
    if not source.is_absolute() or source.is_symlink() or not source.is_file() or not source.stat().st_size:
        raise AppError("Expected an absolute ZYRA_BIN pointing to the trusted installer")
    return [(source, target / ("zyra.exe" if ops == "win32" else "zyra"))]


def copy_supports(source: Path, destination: Path) -> None:
    """复制内置命令，排除单独发布的工具服务及编译中间目录。"""
    component = const.TOOL_SERVICE_COMPONENT
    excluded = {f"{component}.{suffix}" for suffix in ("app", "dist", "build", "onefile-build")}

    for ops in ("darwin", "win32"):
        excluded.update(kernel_assets(ops).values())

    def ignore(directory: str, names: list[str]) -> set[str]:
        """只在平台目录根层过滤独立产物。"""
        return excluded.intersection(names) if Path(directory) == source else set()

    shutil.copytree(source, destination, dirs_exist_ok=True, ignore=ignore)


def prepare_workspace(ops: str, runtime: Path) -> None:
    """在发行目录建立空工作区，运行报告由用户状态目录持有。"""
    parent = runtime / "Contents" if ops == "darwin" else runtime.parent
    (parent / const.STRUCTURE / const.WORKSPACE_DIRECTORY).mkdir(parents=True, exist_ok=True)


async def post_build() -> None:
    """
    应用打包后的自动依赖检查与部署流程。
    """

    async def input_stream() -> None:
        """
        异步读取终端标准输出流内容，并打印实时构建日志。
        """
        async for line in transports.stdout:
            compile_log(line.decode(const.CHARSET, "ignore").strip())

    async def error_stream() -> None:
        """
        异步读取终端错误输出流内容，实时反馈构建异常信息。
        """
        async for line in transports.stderr:
            compile_log(line.decode(const.CHARSET, "ignore").strip())

    async def examine_dependencies() -> None:
        """
        检查所有指定依赖是否存在于虚拟环境中。
        """
        for key, value in dependencies.items():
            for src, dst in value:
                if src.exists():
                    done_list.append((src, dst))
                    compile_log(f"[✓] Read {key} -> {src.name}")
                else:
                    fail_list.append(f"{key}: {src.name}")
                    compile_log(f"[!] Dependency not found -> {src.name}")

        if fail_list:
            raise AppError(f"[!] Incomplete dependencies required {fail_list}")

    async def forward_dependencies() -> None:
        """
        规范化编译产物后拷贝依赖，并完成目录重命名与缓存清理。
        """
        await rename_so_files(ops, target)

        with Progress(
            TextColumn(text_format=f"[bold #80C0FF]{const.APP_DESC} | {{task.description}}", justify="right"),
            SpinnerColumn(style="bold #FFA07A", speed=1, finished_text="[bold #7CFC00]✓"),
            BarColumn(bar_width=None, style="bold #ADD8E6", complete_style="bold #90EE90",
                      finished_style="bold #00CED1"),
            TimeElapsedColumn(),
            TextColumn(
                "[progress.percentage][bold #F0E68C]{task.completed:>2.0f}[/]/[bold #FFD700]{task.total}[/]"
            ), expand=False, console=CONSOLE
        ) as progress:

            task = progress.add_task(description="Dependencies", total=len(done_list))
            for src, dst in done_list:
                if src == s:
                    copy_supports(src, dst)
                elif src.is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                else:
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                progress.advance(task)

        await prepare_macos_bundle_assets(
            ops,
            target.parent.parent,
            macos_bundle_executables(target, launch[1]),
        )

        await rename_sensitive(*rename)

        if ops == "darwin":
            standalone_output = app / f"{const.APP_NAME}.dist"
            if standalone_output.exists():
                await asyncio.to_thread(shutil.rmtree, standalone_output)
                compile_log(f"[✓] 已清理独立模式中间产物 {standalone_output}")

        await sweep_cache_tree(app)

        await asyncio.to_thread(prepare_workspace, ops, rename[-1])

        await edit_plist_fields(ops, rename[-1], {"CFBundleExecutable": launch[1].name})
        await report_binary_info(arch_info)
        if ops == "win32":
            write_windows_installer(app.parent.parent)

    build_start_time = time.time()

    (
        ops,
        app,
        _site_packages,
        target,
        rename,
        compile_cmd,
        launch,
        arch_info,
        support,
    ) = await packaging()

    done_list, fail_list = [], []

    schematic, kit = app.parent.parent / const.SCHEMATIC, const.SUPPORTS
    kernel = schematic / const.KERNEL / support
    r, s = schematic / "resources", schematic / kit / support
    skills = schematic / "skills"

    local_pack, local_file = [
        (r, target / schematic.name / r.name),
        (s, target / schematic.name / kit / s.name),
        (skills, target / schematic.name / skills.name)
    ], [
        launch,
        *installer_dependency(ops, target, os.environ.get("ZYRA_BIN")),
        *((kernel / name, target / schematic.name / const.KERNEL / support / name)
          for name in kernel_assets(ops).values()),
    ]

    dependencies = {
        "本地模块": local_pack,
        "本地文件": local_file,
        "第三方库": []
    }

    await examine_dependencies()

    # Notes: ==== Start compiling ====
    transports = await Terminal.cmd_link(compile_cmd)
    await asyncio.gather(
        *(asyncio.create_task(task()) for task in [input_stream, error_stream])
    )
    if await transports.wait():
        raise AppError("Client compilation failed")

    await forward_dependencies()

    compile_log(f"TimeCost={(time.time() - build_start_time) / 60:.2f} m")


if __name__ == "__main__":
    try:
        if len(sys.argv) == 1:
            os.chdir(Path(__file__).resolve().parent)
            asyncio.run(post_build())
        elif sys.argv[1] == "release":
            from tools.client_release import main

            main(sys.argv[2:])
        elif sys.argv[1] == "kernel":
            parser = argparse.ArgumentParser(prog="build.py kernel")
            parser.add_argument("source", type=Path)
            parser.add_argument("--sha256", required=True)
            args = parser.parse_args(sys.argv[2:])
            folder = "windows" if sys.platform == "win32" else "macos"
            install_kernel(args.source, args.sha256, Path(const.SCHEMATIC) / const.KERNEL / folder)
        else:
            from tools.runtime_release import main

            main()
    except AppError as _e:
        compile_log(_e)
        show_build_result("Fail", "#FF4444")
        sys.exit(1)
    except KeyboardInterrupt:
        show_build_result("Exit", "#FFEE55")
        sys.exit(130)
    else:
        show_build_result("Done", "#00FF88")
        sys.exit(0)
