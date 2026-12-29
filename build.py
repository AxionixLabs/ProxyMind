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
from infrastructure.platform.terminal import Terminal
from infrastructure.update.kernel_manifest import (
    KernelManifest,
    kernel_platform,
    kernel_programs,
    local_kernel_cache,
    parse_kernel_manifest,
    read_manifest,
    verify_kernel_files,
    verify_local_group,
)
from metadata import const
from tools.runtime_feed import (
    TARGETS,
    Catalog,
)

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
    *,
    managed: bool = True,
) -> tuple[Path, ...]:
    """返回 macOS 应用中必须具备执行权限的固定入口。"""
    entries = (target / const.APP_NAME, target / launcher.name)
    if managed:
        return (*entries, target / "zyra")
    group = target / const.SCHEMATIC / const.KERNEL / kernel_platform("darwin")
    return (*entries, *(group / name for name in kernel_programs("darwin")))


class KernelBuild(typing.NamedTuple):
    """本地构建使用已核验的程序组，发行构建改为携带受信安装器。"""

    source: Path
    bundle: KernelManifest
    installer: Path | None = None
    installer_sha256: str | None = None


KERNEL_NOTICES = {"LICENSE": "kernel.LICENSE", "NOTICE": "kernel.NOTICE"}


def seal_macos_bundle(app: Path) -> None:
    """在入口和资源全部就位后完成本地签名，保留内核和安装器的原始签名。"""
    binary = app / "Contents" / "MacOS"
    assets = binary / const.SCHEMATIC
    notices = assets / const.KERNEL
    # MacOS 下的资源也会作为嵌套代码检查。显式列出宿主文件，递归签名会改写原生程序。
    resources = sorted(
        path for directory in (assets / "resources", assets / "skills")
        for path in directory.rglob("*") if path.is_file() and not path.is_symlink()
    )
    resources.extend(notices / name for name in KERNEL_NOTICES.values())
    if (notices / "manifest.json").is_file():
        resources.append(notices / "manifest.json")

    codesign = "/usr/bin/codesign"
    sign = [codesign, "--force", "--sign", "-", "--timestamp=none"]
    try:
        subprocess.run([*sign, binary / const.APP_NAME], check=True)
        subprocess.run([*sign, *resources], check=True)
        subprocess.run([*sign, app], check=True)
        subprocess.run([codesign, "--verify", "--strict", binary / const.APP_NAME], check=True)
        subprocess.run([codesign, "--verify", "--deep", "--strict", app], check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise AppError(f"macOS 应用签名或验证失败: {app}: {error}") from error
    compile_log(f"[✓] macOS 本地签名验证通过 {app}")


def verify_packaged_kernel(binary: Path, ops: str, kernel: KernelBuild) -> None:
    """对最终产物复核原生程序、清单及许可，避免签名等步骤改变交付内容。"""
    notices = binary / const.SCHEMATIC / const.KERNEL
    expected = set(KERNEL_NOTICES.values())
    if kernel.installer is None:
        expected.update(("manifest.json", kernel_platform(ops)))
        if parse_kernel_manifest(read_manifest(notices)) != kernel.bundle:
            raise AppError("Local kernel manifest changed during client build")
        verify_local_group(notices, ops, kernel.bundle)
    else:
        installer = binary / ("zyra.exe" if ops == "win32" else "zyra")
        with installer.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != kernel.installer_sha256:
                raise AppError("Installer changed during client build")
    if {path.name for path in notices.iterdir()} != expected:
        raise AppError("Unexpected native files in client kernel directory")
    verify_kernel_files(kernel.bundle, notices, KERNEL_NOTICES)


def kernel_assets(ops: str) -> dict[str, str]:
    """列出单平台交付包的原生程序和许可文件。"""
    platform = kernel_platform(ops)
    return {
        **{f"{platform}/{name}": name for name in kernel_programs(ops)},
        **KERNEL_NOTICES,
    }


def kernel_digest(ops: str, bundle: KernelManifest) -> str:
    """按安装器的定序元组核对目标平台、版本、文件长度及内容摘要。"""
    entries = []
    for path, name in kernel_assets(ops).items():
        if path in KERNEL_NOTICES:
            continue
        spec = bundle.files.get(path)
        if spec is None:
            raise AppError(f"Missing runtime asset: {path}")
        entries.append((name, spec.size, spec.sha256))
    manifest = (1, "kernel", TARGETS[ops], bundle.version, entries)
    return hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode()).hexdigest()


def validate_sdk(bundle: KernelManifest) -> None:
    """核对实际安装的宿主 SDK 版本和 pip 记录的 wheel 摘要。"""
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


def prepare_sdk(source: Path, bundle: KernelManifest) -> None:
    """仅当已安装的 SDK 不一致时才从复核后的本地副本安装。"""
    try:
        validate_sdk(bundle)
    except AppError:
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary)
            wheel = bundle.wheel
            shutil.copyfile(source / "sdk" / wheel, stage / wheel)
            verify_kernel_files(bundle, stage, {"sdk/" + wheel: wheel})
            subprocess.run([
                sys.executable, "-m", "pip", "install", "--no-index", "--no-deps",
                "--force-reinstall", str(stage / wheel),
            ], check=True)
        validate_sdk(bundle)


def read_kernel(source: Path, *, checksum: str | None = None, cached: bool = False) -> tuple[KernelManifest, bytes]:
    """完整交付包先验清单和所有平台文件，离线开发记录仅持有清单和两份许可。"""
    data = read_manifest(source)
    if checksum is not None and hashlib.sha256(data).hexdigest() != checksum.lower():
        raise AppError("Runtime manifest checksum mismatch")
    bundle = parse_kernel_manifest(data)
    paths = list(KERNEL_NOTICES)
    if not cached:
        verify_local_group(source, sys.platform, bundle)
        paths.append("sdk/" + bundle.wheel)
    verify_kernel_files(bundle, source, {name: name for name in paths})
    return bundle, data


def install_kernel(source: Path, checksum: str, target: Path) -> None:
    """开发准备仅安装 SDK，并原子更新清单与许可，不复制平台程序。"""
    bundle, data = read_kernel(source, checksum=checksum)
    if any(folder.is_symlink() for folder in (target, target.parent, target.parent.parent)):
        raise AppError(f"Redirected SDK cache: {target}")
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        stage = Path(temporary)
        for name in KERNEL_NOTICES:
            shutil.copyfile(source / name, stage / name)
        verify_kernel_files(bundle, stage, {name: name for name in KERNEL_NOTICES})
        (stage / "manifest.json").write_bytes(data)
        prepare_sdk(source, bundle)
        for name in (*KERNEL_NOTICES, "manifest.json"):
            (stage / name).replace(target / name)


def verify_installer(ops: str, bundle: KernelManifest, configured: str | None) -> tuple[Path, str]:
    """只核对可信安装器的内嵌目录，不联网或安装原生组件。"""
    installer = Path(configured or "")
    if not installer.is_absolute() or installer.is_symlink() or not installer.is_file() or not installer.stat().st_size:
        raise AppError("Expected an absolute ZYRA_BIN pointing to the trusted installer")
    with installer.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    try:
        result = subprocess.run(
            [str(installer), "catalog", "kernel"], check=True, capture_output=True, timeout=15,
        )
        catalog = Catalog.model_validate_json(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise AppError("Missing or invalid embedded kernel catalog in ZYRA_BIN") from error
    if catalog.component != "kernel" or catalog.target != TARGETS[ops]:
        raise AppError("Unexpected embedded kernel catalog target")
    release = catalog.releases[0]
    if release.version != bundle.version or release.manifestSha256 != kernel_digest(ops, bundle):
        raise AppError("Embedded kernel catalog and SDK distribution disagree")
    return installer, digest


def prepare_local_cache(root: Path, ops: str) -> Path:
    """复用本地完整交付包。首次构建或上游更新时，在临时目录完成校验后再替换。"""
    from tools.client_release import (
        prepare_host,
        run,
    )

    source = root.parent / "Eidos"
    cache = local_kernel_cache(root, ops)
    if any(path.is_symlink() for path in (source, source / "dist", cache, cache.parent, cache.parent.parent)):
        raise AppError("Redirected kernel build directory")
    if cache.exists():
        current = parse_kernel_manifest(read_manifest(cache))
        if not (source / ".git").exists() or run(source, "git", "rev-parse", "HEAD", capture=True) == current.revision:
            return cache
    if not (source / "tools/host_bundle.py").is_file():
        raise AppError(
            f"未找到 {source / 'dist/manifest.json'}。请将 Eidos 放到项目同级目录。"
            "使用发行安装器时也可执行 python build.py kernel <目录> --sha256 <清单摘要>。"
        )
    cache.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache.parent) as temporary:
        stage = Path(temporary) / "bundle"
        prepare_host(ops, source, stage)
        read_kernel(stage)
        previous = Path(temporary) / "previous"
        if cache.exists():
            cache.rename(previous)
        try:
            stage.rename(cache)
        except OSError:
            if previous.exists():
                previous.rename(cache)
            raise
    return cache


def prepare_kernel(root: Path, *, environment: typing.Mapping[str, str] | None = None) -> KernelBuild:
    """默认离线装配本地程序组，指定安装器的发行构建仍严格核对独立清单。"""
    env = os.environ if environment is None else environment
    configured = env.get("EIDOS_BUILD_DIST")
    source = Path(configured) if configured is not None else root.parent / "Eidos" / "dist"
    if not source.is_absolute():
        raise AppError("EIDOS_BUILD_DIST must be absolute")
    manifest = source / "manifest.json"
    cached = configured is None and not manifest.exists() and not manifest.is_symlink()
    if "ZYRA_BIN" not in env:
        if cached:
            source = prepare_local_cache(root, sys.platform)
        bundle, _ = read_kernel(source)
        prepare_sdk(source, bundle)
        compile_log(f"已核验本地执行内核 {bundle.version} ({bundle.revision[:8]}) {source}")
        return KernelBuild(source, bundle)
    if cached:
        source = root / ".cache/kernel" / sys.platform
        if not (source / "manifest.json").is_file():
            raise AppError(f"未找到 {manifest}。请执行 python build.py kernel <目录> --sha256 <清单摘要>。")
    bundle, _ = read_kernel(source, cached=cached)
    installer, digest = verify_installer(sys.platform, bundle, env.get("ZYRA_BIN"))
    if cached:
        validate_sdk(bundle)
    else:
        prepare_sdk(source, bundle)
    return KernelBuild(source, bundle, installer, digest)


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
    KernelBuild,
]:
    """
    构建独立应用的打包编译命令与目录结构信息。
    """
    try:
        import nuitka
    except ImportError as error:
        raise AppError(f"Use Nuitka {nuitka_version} for stable builds") from error
    kernel = prepare_kernel(Path(__file__).resolve().parent)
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
        # 生成的协议类型集中在一个大型模块中，逐条优化会显著拖慢构建。
        "--noinclude-custom-mode=agent_runtime.generated.v2_all:bytecode",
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

    return ops, app, site_packages, target, rename, compile_cmd, launch, arch_info, kernel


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
                if src.is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                else:
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                progress.advance(task)

        await prepare_macos_bundle_assets(
            ops,
            target.parent.parent,
            macos_bundle_executables(target, launch[1], managed=kernel.installer is not None),
        )

        await rename_sensitive(*rename)

        if ops == "darwin":
            standalone_output = app / f"{const.APP_NAME}.dist"
            if standalone_output.exists():
                await asyncio.to_thread(shutil.rmtree, standalone_output)
                compile_log(f"[✓] 已清理独立模式中间产物 {standalone_output}")

        await sweep_cache_tree(app)

        binary = rename[-1]
        if ops == "darwin":
            await edit_plist_fields(ops, rename[-1], {"CFBundleExecutable": launch[1].name})
            await asyncio.to_thread(seal_macos_bundle, rename[-1])
            binary = rename[-1] / "Contents" / "MacOS"
        await asyncio.to_thread(verify_packaged_kernel, binary, ops, kernel)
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
        kernel,
    ) = await packaging()

    done_list, fail_list = [], []

    schematic = app.parent.parent / const.SCHEMATIC
    notices = target / const.SCHEMATIC / const.KERNEL
    installer = target / ("zyra.exe" if ops == "win32" else "zyra")
    r = schematic / "resources"
    skills = schematic / "skills"

    local_pack, local_file = [
        (r, target / schematic.name / r.name),
        (skills, target / schematic.name / skills.name)
    ], [
        launch,
        *((kernel.source / name, notices / destination) for name, destination in KERNEL_NOTICES.items()),
    ]
    if kernel.installer is not None:
        local_file.append((kernel.installer, installer))
    else:
        platform = kernel_platform(ops)
        local_file.append((kernel.source / "manifest.json", notices / "manifest.json"))
        local_file.extend(
            (kernel.source / platform / name, notices / platform / name) for name in kernel_programs(ops)
        )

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
            install_kernel(args.source, args.sha256, Path(__file__).resolve().parent / ".cache/kernel" / sys.platform)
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
