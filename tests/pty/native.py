"""只为终端验收选择原生伪终端，不参与应用运行。"""

import os
import typing
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class TerminalSize:
    """描述交互式进程使用的终端字符尺寸。"""

    rows: int = 24
    columns: int = 80

    def __post_init__(self) -> None:
        """拒绝原生终端无法表示的行列值。"""
        if isinstance(self.rows, bool) or not isinstance(self.rows, int):
            raise TypeError("terminal rows must be an integer")
        if isinstance(self.columns, bool) or not isinstance(self.columns, int):
            raise TypeError("terminal columns must be an integer")
        if not 1 <= self.rows <= 32767:
            raise ValueError("terminal rows must be between 1 and 32767")
        if not 1 <= self.columns <= 32767:
            raise ValueError("terminal columns must be between 1 and 32767")


class PtyEndOfFile(Exception):
    """表示原生伪终端的输出已经完整关闭。"""


class NativePtyBackend(typing.Protocol):
    """定义同步原生 PTY 的内部平台边界。

    实现方拥有原生终端与进程树；阻塞调用只允许由验收用例的独立读取线程
    驱动，`close` 必须解除正在进行的读取并可重复调用。
    """

    @property
    def pid(self) -> int:
        """返回根子进程标识。"""
        ...

    def read(self, size: int) -> bytes:
        """阻塞读取原始终端字节，关闭时抛出 `PtyEndOfFile`。"""
        ...

    def write(self, data: bytes) -> int:
        """完整写入原生终端输入。"""
        ...

    def close_input(self) -> None:
        """向终端交付 EOF 并拒绝后续输入。"""
        ...

    def resize(self, size: TerminalSize) -> None:
        """更新原生终端行列。"""
        ...

    def interrupt(self) -> None:
        """向终端前台进程发送 Ctrl-C。"""
        ...

    def is_alive(self) -> bool:
        """判断根子进程是否仍在运行。"""
        ...

    def wait(self) -> int:
        """取得已退出根进程的退出码并关闭终端输出。"""
        ...

    def terminate(self) -> None:
        """终止所拥有的进程树。"""
        ...

    def kill(self) -> None:
        """强制终止所拥有的进程树。"""
        ...

    def close(self) -> None:
        """幂等释放终端、进程与平台句柄。"""
        ...


def spawn_native_pty(
    argv: typing.Sequence[str],
    *,
    cwd: Path,
    env: typing.Mapping[str, str],
    size: TerminalSize,
) -> NativePtyBackend:
    """选择当前平台的原生 PTY adapter 并创建进程。"""
    if not argv:
        raise ValueError("interactive process argv must not be empty")
    if os.name == "nt":
        from .windows import WindowsPtyBackend

        return WindowsPtyBackend(argv, cwd=cwd, env=env, size=size)
    if os.name == "posix":
        from .posix import PosixPtyBackend

        return PosixPtyBackend(argv, cwd=cwd, env=env, size=size)
    raise RuntimeError(f"native PTY is not supported on platform: {os.name}")


if __name__ == '__main__':
    pass
