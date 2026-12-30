import struct

from infrastructure.sidecars.assets import (
    WINDOWS_DESKTOP_EXECUTABLE,
    WINDOWS_DESKTOP_LIBRARIES,
)


def windows_image(*, dll: bool = False, machine: int = 0x8664, managed: bool = False) -> bytes:
    header = bytearray(512)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 60, 64)
    struct.pack_into("<4sHH12xHHH", header, 64, b"PE\0\0", machine, 1, 240, 0x2002 if dll else 2, 0x20B)
    if managed:
        struct.pack_into("<II", header, 64 + 248, 0x4000, 72)
    return bytes(header)


def windows_driver() -> dict[str, bytes]:
    return {
        WINDOWS_DESKTOP_EXECUTABLE: windows_image(),
        **{name: windows_image(dll=True) for name in WINDOWS_DESKTOP_LIBRARIES},
        "LICENSE.md": b"license",
    }


def windows_runtime() -> dict[str, bytes]:
    return {**windows_driver(), "SOURCE.txt": b"source", "SkyComputer-source.zip": b"fixture"}
