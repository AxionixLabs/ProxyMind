# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import sys
import typing

from prompt_toolkit.input.base import Input
from prompt_toolkit.input.win32 import (
    DWORD,
    EventTypes,
    INPUT_RECORD,
    KEY_EVENT_RECORD,
    Vt100ConsoleInputReader,
    Win32Input,
)
from prompt_toolkit.keys import Keys

from .keyboard import EnhancedVt100Parser

_VK_MENU = 0x12
_VK_ESCAPE = 0x1B


class WindowsConPtyInputReader(Vt100ConsoleInputReader):
    """读取 Windows 控制台的 Esc 虚拟键和 Alt 合成字符。

    Windows ConPTY 会把不能表示为普通虚拟键的字符编码为 Alt 合成事件，
    最终 Unicode 码元只出现在 `VK_MENU` 的 key-up 记录中。实现方必须保留
    Vt100 reader 的解析与关闭生命周期，只扩展字符事件接收条件。
    """

    def __init__(self) -> None:
        super().__init__()
        parser = self._vt100_parser
        self._vt100_parser = EnhancedVt100Parser(parser.feed_key_callback)

    @property
    def enhanced_parser(self) -> EnhancedVt100Parser:
        """返回当前 reader 独占的增强 VT 解析器。"""
        return self._vt100_parser

    def _get_keys(
        self,
        read: DWORD,
        input_records: typing.Sequence[INPUT_RECORD],
    ) -> typing.Iterator[str]:
        """按批次交给 VT 解析器，避免大段粘贴时逐字符重扫已收到的全部内容。"""
        characters = []
        for index in range(read.value):
            input_record = input_records[index]
            if input_record.EventType not in EventTypes:
                continue
            event = getattr(
                input_record.Event,
                EventTypes[input_record.EventType],
            )
            if not isinstance(event, KEY_EVENT_RECORD):
                continue
            char = event.uChar.UnicodeChar
            if event.KeyDown and event.VirtualKeyCode == _VK_ESCAPE and char == "\x00":
                char = "\x1b"
            if char == "\x00":
                continue
            if event.KeyDown or event.VirtualKeyCode == _VK_MENU:
                characters.append(char)
        if characters:
            yield "".join(characters)


def create_windows_input(stream: typing.TextIO) -> Input:
    """创建保留 ConPTY Unicode 事件的 Windows prompt_toolkit 输入。"""
    if sys.platform != "win32":
        raise RuntimeError("Windows terminal input is only available on win32")
    input_obj = Win32Input(stream)
    previous_reader = input_obj.console_input_reader
    if not isinstance(previous_reader, Vt100ConsoleInputReader):
        # 只扩展当前终端的无字符虚拟键映射，避免修改第三方类的共享表。
        previous_reader.keycodes = {**previous_reader.keycodes, _VK_ESCAPE: Keys.Escape}
        return input_obj
    input_obj.console_input_reader = WindowsConPtyInputReader()
    previous_reader.close()
    return input_obj


def windows_enhanced_parser(
    input_obj: Input,
) -> EnhancedVt100Parser | None:
    """返回 Windows VT 输入已安装的增强解析器。"""
    if not isinstance(input_obj, Win32Input):
        return None
    reader = input_obj.console_input_reader
    if not isinstance(reader, WindowsConPtyInputReader):
        return None
    return reader.enhanced_parser


if __name__ == '__main__':
    pass
