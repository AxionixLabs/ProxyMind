# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""仅在显式加载时校验原生客户端的独立性和实机验收条件。"""

import os
from importlib import (
    metadata,
    util,
)
from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    """允许离线单测和真实内核联调复用同一份环境检查。"""
    parser.addoption("--require-eidos", action="store_true", help="强制使用本机原生内核，禁止跳过用例")


def pytest_configure(config: pytest.Config) -> None:
    """拒绝可导入的源码、已安装的开发包和无效的联调路径。"""
    if util.find_spec("agent_runtime") is not None or any(metadata.distributions(name="agent-runtime-sdk")):
        raise pytest.UsageError("原生客户端验收需要未安装 Eidos Python SDK 的环境")
    if not config.getoption("--require-eidos"):
        return
    binary = Path(os.environ.get("EIDOS_SERVER_BIN", ""))
    if not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
        raise pytest.UsageError("EIDOS_SERVER_BIN 必须指向可执行的原生内核绝对路径")
    if os.environ.get("EIDOS_SERVER_URL"):
        raise pytest.UsageError("本机联调不能设置 EIDOS_SERVER_URL")
    config.pluginmanager.register(RequireExecution())


class RequireExecution:
    """实机测试套件中的跳过也使本轮验收失败。"""

    def __init__(self) -> None:
        """每次测试会话独立计数。"""
        self.skipped = 0

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        """识别模块级跳过，防止只执行剩余文件就报告成功。"""
        if report.skipped:
            self.skipped += 1

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        """覆盖测试体和夹具中发生的跳过。"""
        if report.skipped:
            self.skipped += 1

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        """保留原始错误退出状态和 pytest 的跳过原因。"""
        if self.skipped and session.exitstatus == pytest.ExitCode.OK:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED


if __name__ == '__main__':
    pass
