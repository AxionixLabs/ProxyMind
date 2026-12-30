import sys
from pathlib import Path

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    """显式启用会打开专用测试窗口的原生桌面验收。"""
    parser.addoption("--cua-native", action="store_true", help="Run desktop tests against the native GUI fixture")
    parser.addoption("--cua-macos-executable", type=Path, help="Absolute macOS development bundle executable")
    parser.addoption("--cua-windows-executable", type=Path, help="Absolute Windows test executable")


@pytest.fixture
def native_executable(repository_root: Path, pytestconfig: pytest.Config) -> Path:
    """定位原生测试共用的 Windows 资产，未启用时明确跳过。"""
    if not pytestconfig.getoption("--cua-native") or sys.platform != "win32":
        pytest.skip("Requires --cua-native and an interactive Windows desktop")
    executable = pytestconfig.getoption("--cua-windows-executable") or repository_root / (
        "artifacts/runtimes/cua/win-x64/0.2.0/runtime/desktop-sidecar.exe")
    assert executable.is_absolute() and executable.is_file(), "Build the native sidecar first"
    return executable


@pytest.fixture
def macos_executable(repository_root: Path, pytestconfig: pytest.Config) -> Path:
    """定位已签名的 macOS 开发产物，不以 mock 代替原生进程。"""
    if not pytestconfig.getoption("--cua-native") or sys.platform != "darwin":
        pytest.skip("Requires --cua-native on macOS")
    executable = pytestconfig.getoption("--cua-macos-executable") or repository_root / (
        "artifacts/runtimes/cua/macos-arm64/0.2.0/runtime/DesktopSidecar.app/Contents/MacOS/desktop-sidecar")
    assert executable.is_absolute() and executable.is_file(), "Build the signed macOS bundle first"
    return executable.resolve()
