import os

import pytest


@pytest.fixture
def file_search_path() -> str:
    """补全场景直接使用测试进程已配置的命令路径，不触发运行库安装。"""
    return os.pathsep.join(os.get_exec_path())
