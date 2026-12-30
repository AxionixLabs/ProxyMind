# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""为脚本运行库和原生桌面驱动准备同一固定提交的独立工作区。"""

from pathlib import Path

from infrastructure.errors import AppError
from tools.runtime_export import run

SKY_REPOSITORY = "https://github.com/PlaxtonFlarion/Sky.git"
SKY_REVISION = "1b0b894b70e93a28c199ed29a7dd9391ea6b845b"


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


if __name__ == '__main__':
    pass
