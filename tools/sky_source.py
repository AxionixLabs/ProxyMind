# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""为脚本运行库和原生桌面驱动准备同一固定提交的独立工作区。"""

import os
import re
import shutil
import sys
import tempfile
import typing
from pathlib import Path

from infrastructure.errors import AppError
from tools.runtime_export import run

SKY_REPOSITORY = "https://github.com/PlaxtonFlarion/Sky.git"
ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache/sky"
REF = "refs/heads/main"


def _validate(revision: str) -> str:
    """只接受完整提交，禁止将用户输入当作 Git 选项或可移动引用。"""
    if not re.fullmatch("[0-9a-f]{40}", revision) or revision == "0" * 40:
        raise AppError("SKY_REVISION must be a full lowercase 40-character commit SHA")
    return revision


def resolve(environment: typing.Mapping[str, str] | None = None) -> str:
    """每次构建只查询一次远端分支，显式重建沿用给定的提交。"""
    env = os.environ if environment is None else environment
    if "SKY_REVISION" in env:
        return _validate(env["SKY_REVISION"])
    line = run(ROOT, "git", "ls-remote", "--exit-code", "--refs", SKY_REPOSITORY, REF, capture=True)
    match = re.fullmatch(r"([0-9a-f]{40})\t" + re.escape(REF), line)
    if not match:
        raise AppError("Cannot resolve Sky main. Check Git access or set SKY_REVISION")
    return _validate(match[1])


def _repository(revision: str) -> str:
    """只缓存指定提交的 Git 对象，原子发布后由独立工作树复核。"""
    cached = CACHE / revision
    if not cached.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=CACHE) as folder:
            bare = Path(folder) / "objects.git"
            bare.mkdir()
            run(bare, "git", "init", "--bare", "--quiet")
            run(bare, "git", "fetch", "--depth=1", "--no-tags", SKY_REPOSITORY, revision + ":refs/heads/source")
            run(bare, "git", "fsck", "--strict", "--no-reflogs", revision)
            try:
                bare.rename(cached)
            except OSError:
                if not cached.is_dir():
                    raise
    if cached.is_symlink() or not cached.is_dir() or cached.resolve() != cached:
        raise AppError("Invalid Sky object cache")
    return cached.as_uri()


def verify_checkout(source: Path, revision: str) -> None:
    """安装依赖和执行构建脚本前后均检查提交与工作区。"""
    if (
        run(source, "git", "rev-parse", "HEAD", capture=True) != revision
        or run(source, "git", "status", "--porcelain", capture=True)
    ):
        raise AppError("Expected a clean Sky checkout at " + revision)


def checkout(stage: Path, revision: str) -> Path:
    """只在新目录内检出固定版本，不复用本机未校验的工作树。"""
    _validate(revision)
    print(f"Sky {revision}", file=sys.stderr, flush=True)
    source = stage / "Sky"
    source.mkdir()
    run(source, "git", "init", "--quiet")
    run(source, "git", "fetch", "--depth=1", "--no-tags", _repository(revision), revision)
    run(source, "git", "fsck", "--strict", "--no-reflogs", revision)
    run(source, "git", "checkout", "--quiet", "--detach", revision)
    verify_checkout(source, revision)
    run(source, "node", "--no-addons", "drivers/computer/contract.mts", "mcp", str(ROOT))
    return source


def prepare_driver(stage: Path, resources: Path) -> Path:
    """在编译前归档固定提交的驱动源码、许可与来源，避免包含本机构建缓存。"""
    revision = resolve()
    checkout_root = checkout(stage, revision)
    package = checkout_root / "drivers/computer"
    resources.mkdir(parents=True)
    source = f"{SKY_REPOSITORY}\n{revision}"
    (resources / "SOURCE.txt").write_text(source + "\n", encoding="utf-8", newline="\n")
    run(package, "node", "--no-addons", "contract.mts", "swift", str(package.resolve()),
        "--archive", str((resources / "SkyComputer-source.zip").resolve()), "--revision", revision)
    shutil.copy2(package / "LICENSE.md", resources)
    return package


def verify_driver(package: Path, executable: Path) -> None:
    """使用同一固定提交的探针核对驱动进程的三种会话边界。"""
    run(package, "node", "--no-addons", "verify_protocol.mts", str(executable.resolve()))


if __name__ == '__main__':
    pass
