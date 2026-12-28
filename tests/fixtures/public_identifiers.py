# -*- coding: utf-8 -*-

"""集中记录必须与已发布版本一致的命令、配置键和二进制文件名，独立于生产常量。"""

COMMAND = "mind"
MACOS_BUNDLE_ID = "Mind"
LAUNCHER_PACKAGE = "@craftline/mind"
RESUME = f"{COMMAND} resume"
SERVICE_COMPONENT = "helix"
SERVICE_OPTION = "--helix"
LINK = "/helix-link"
UNLINK = "/helix-unlink"
MODE = "/helix-mode"
HOME = "/helix-home"
STOP = "/helix-stop"

CONFIG_HOME_ENV = "MIND_HOME"
STATE_HOME_ENV = "MIND_STATE_HOME"
DISABLE_UPDATE_ENV = "MIND_NO_UPDATE_CHECK"
DISABLE_KEYBOARD_ENV = "MIND_TUI_DISABLE_KEYBOARD_ENHANCEMENT"
SERVICE_HOME_ENV = "HELIX_HOME"
SERVICE_STORAGE_ENV = "HELIX_STORAGE_ROOT"
DEFAULT_HOME = ".mind"
DEFAULT_SERVICE_HOME = ".helix"

WINDOWS_EXECUTABLE = "mind.exe"
WINDOWS_LAUNCHER = "mind.bat"
MACOS_SERVICE_BUNDLE = "helix.app"
WINDOWS_SERVICE_DIRECTORY = "helix.dist"
