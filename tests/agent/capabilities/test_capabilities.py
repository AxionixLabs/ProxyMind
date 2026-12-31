# -*- coding: utf-8 -*-

from pathlib import Path

import pytest

from agent.capabilities import (
    InMemoryFilesystemCapability,
    InMemoryToolServiceCapability,
    LocalFilesystemCapability,
)
from agent.ports import CapabilityError


@pytest.mark.anyio
async def test_in_memory_tool_service_serializes_lifecycle_and_close() -> None:
    calls: list[str] = []

    async def start() -> None:
        calls.append("start")

    async def restart() -> None:
        calls.append("restart")

    async def stop() -> None:
        calls.append("stop")

    async def close() -> None:
        calls.append("close")

    capability = InMemoryToolServiceCapability(
        on_start=start,
        on_restart=restart,
        on_stop=stop,
        on_close=close,
    )

    assert capability.state == "stopped"
    await capability.ensure_ready()
    await capability.ensure_ready()
    await capability.restart()
    await capability.stop()
    await capability.aclose()
    await capability.aclose()

    assert capability.state == "closed"
    assert calls == ["start", "restart", "stop", "close"]
    with pytest.raises(CapabilityError) as captured:
        await capability.ensure_ready()
    assert captured.value.code == "tool_service_closed"


@pytest.mark.anyio
async def test_in_memory_tool_service_normalizes_start_failure() -> None:
    async def fail() -> None:
        raise RuntimeError("not ready")

    capability = InMemoryToolServiceCapability(on_start=fail)
    with pytest.raises(CapabilityError) as captured:
        await capability.ensure_ready()

    assert captured.value.code == "tool_service_start_failed"
    assert captured.value.retryable is True
    assert capability.state == "failed"


@pytest.mark.anyio
async def test_local_filesystem_is_root_confined_and_atomic(tmp_path: Path) -> None:
    capability = LocalFilesystemCapability(tmp_path)

    await capability.write_text("nested/value.txt", "hello")
    assert await capability.exists("nested/value.txt") is True
    assert await capability.read_text("nested/value.txt") == "hello"
    assert await capability.list_files("nested") == ("nested/value.txt",)

    with pytest.raises(CapabilityError) as captured:
        await capability.read_text("../outside.txt")
    assert captured.value.code == "filesystem_path_forbidden"

    with pytest.raises(CapabilityError) as absolute:
        await capability.exists(str(tmp_path / "nested" / "value.txt"))
    assert absolute.value.code == "filesystem_path_invalid"

    await capability.aclose()


@pytest.mark.anyio
async def test_local_filesystem_rejects_directory_as_file(tmp_path: Path) -> None:
    capability = LocalFilesystemCapability(tmp_path)
    (tmp_path / "directory").mkdir()

    with pytest.raises(CapabilityError) as captured:
        await capability.read_text("directory")
    assert captured.value.code == "filesystem_not_file"

    with pytest.raises(CapabilityError) as listed:
        await capability.list_files("directory/missing.txt")
    assert listed.value.code == "filesystem_not_found"

    await capability.aclose()


@pytest.mark.anyio
async def test_in_memory_filesystem_preserves_root_and_error_semantics() -> None:
    capability = InMemoryFilesystemCapability((("nested/value.txt", "hello"),))

    assert await capability.exists("nested") is True
    assert await capability.list_files("nested") == ("nested/value.txt",)
    assert await capability.read_text("nested/value.txt") == "hello"
    await capability.write_text("new.txt", "created")
    assert await capability.list_files() == ("new.txt",)

    with pytest.raises(CapabilityError) as forbidden:
        await capability.exists("../outside.txt")
    assert forbidden.value.code == "filesystem_path_forbidden"

    await capability.aclose()
    with pytest.raises(CapabilityError) as closed:
        await capability.exists("nested")
    assert closed.value.code == "filesystem_closed"


def test_capability_error_is_stable_and_copyable() -> None:
    details = {"attempt": 2, "nested": {"ok": True}}
    error = CapabilityError(
        "process_spawn_failed",
        "spawn failed",
        retryable=True,
        details=details,
    )

    details["attempt"] = 9
    snapshot = error.to_dict()
    assert snapshot == {
        "code": "process_spawn_failed",
        "message": "spawn failed",
        "retryable": True,
        "details": {"attempt": 2, "nested": {"ok": True}},
    }
    snapshot["details"]["attempt"] = 7
    assert error.details["attempt"] == 2
