import os
from pathlib import Path

import pytest

from infrastructure.config.paths import resolve_application_layout
from infrastructure.platform.shell_tools import SHELL_TOOL_LAYOUT


@pytest.fixture
def file_search_path(repository_root: Path) -> str:
    """为绕过 CLI 启动流程的补全场景解析随附的搜索工具。"""
    layout = resolve_application_layout(entry_file=repository_root / "mind.py")
    folder, _ = SHELL_TOOL_LAYOUT["rg"]
    return os.pathsep.join((str(layout.supports / folder), *os.get_exec_path()))
