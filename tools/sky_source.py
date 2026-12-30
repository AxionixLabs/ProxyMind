# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""为脚本运行库和原生桌面驱动准备同一固定提交的独立工作区。"""

import shutil
import zipfile
from pathlib import Path

from infrastructure.errors import AppError
from tools.runtime_export import run

SKY_REPOSITORY = "https://github.com/PlaxtonFlarion/Sky.git"
SKY_REVISION = "69691c08f2d44306b09cab165deace0083d36d4a"


def checkout(stage: Path) -> Path:
    """只在新目录内检出固定版本，不复用本机未校验的工作树。"""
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
    return source


def prepare_driver(stage: Path, resources: Path) -> Path:
    """在编译前归档固定提交的驱动源码、许可与来源，避免包含本机构建缓存。"""
    checkout_root = checkout(stage)
    package = checkout_root / "drivers/computer"
    resources.mkdir(parents=True)
    source = f"{SKY_REPOSITORY}\n{SKY_REVISION}"
    (resources / "SOURCE.txt").write_text(source + "\n", encoding="utf-8", newline="\n")
    with zipfile.ZipFile(resources / "SkyComputer-source.zip", "x", zipfile.ZIP_DEFLATED) as archive:
        archive.comment = source.encode("ascii")
        for path in sorted(package.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"Sky driver source contains a symlink: {path}")
            if path.is_file():
                archive.write(path, path.relative_to(checkout_root))
    shutil.copy2(package / "LICENSE.md", resources)
    return package


if __name__ == '__main__':
    pass
