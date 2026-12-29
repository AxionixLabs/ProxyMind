# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import argparse
import sys
import typing
from pathlib import Path

from sidecars.helix.utilities import const
from sidecars.helix.utilities.paths import APP_ENTRY_NAMES


class ServiceCommandLine:
    """定义本地工具服务可接受的启动参数。"""

    def __init__(self) -> None:
        """配置帮助文案和日志级别选项。"""
        entry = Path(sys.argv[0]).name
        self._parser = argparse.ArgumentParser(
            prog=entry if entry.lower() in APP_ENTRY_NAMES else "python -m sidecars.helix.service",
            description=f"{const.APP_DESC} · {const.APP_CN}",
        )

        self._parser.add_argument(
            "--level", default="INFO", type=str,
            choices=["DEBUG", "INFO", "WARN", "ERROR", "CRITICAL"],
            help="level: DEBUG / INFO / WARN / ERROR / CRITICAL"
        )

    def parse_args(self, args: typing.Sequence[str] | None = None) -> argparse.Namespace:
        """解析传入的参数，默认读取当前进程的命令行。"""
        return self._parser.parse_args(args)


if __name__ == '__main__':
    pass
