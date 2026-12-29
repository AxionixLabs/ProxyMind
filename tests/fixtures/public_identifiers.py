# -*- coding: utf-8 -*-

"""集中记录必须与已发布版本一致的命令、配置键和二进制文件名，独立于生产常量。"""

COMMAND = "pika"
MACOS_BUNDLE_ID = "Pika"
LAUNCHER_PACKAGE = "@popkit/pika"
RESUME = f"{COMMAND} resume"
SERVICE_COMPONENT = "helix"
SERVICE_OPTION = "--helix"
LINK = "/helix-link"
UNLINK = "/helix-unlink"
MODE = "/helix-mode"
HOME = "/helix-home"
STOP = "/helix-stop"

CONFIG_HOME_ENV = "PIKA_HOME"
STATE_HOME_ENV = "PIKA_STATE_HOME"
DISABLE_UPDATE_ENV = "PIKA_NO_UPDATE_CHECK"
DISABLE_KEYBOARD_ENV = "PIKA_TUI_DISABLE_KEYBOARD_ENHANCEMENT"
SERVICE_HOME_ENV = "HELIX_HOME"
SERVICE_STORAGE_ENV = "HELIX_STORAGE_ROOT"
DEFAULT_HOME = ".pika"
DEFAULT_SERVICE_HOME = ".helix"

WINDOWS_EXECUTABLE = "pika.exe"
WINDOWS_LAUNCHER = "pika.bat"
MACOS_SERVICE_BUNDLE = "helix.app"
WINDOWS_SERVICE_DIRECTORY = "helix.dist"
