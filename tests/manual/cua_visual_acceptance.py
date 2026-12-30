"""通过真实 TUI 和模型操作专用窗口，保存输入结果与原生覆盖层采样。"""

import argparse
import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from pydantic import (
    JsonValue,
    TypeAdapter,
)
from tests.fixtures import public_identifiers as published

class ControlledWindow:
    """与验收夹具交换窗口状态。"""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        """绑定测试进程。"""
        self.process = process

    async def exchange(self, command: str) -> bytes:
        """读取测试窗口的实际结果。"""
        assert self.process.stdin and self.process.stdout
        self.process.stdin.write(command.encode() + b"\n")
        await self.process.stdin.drain()
        return await asyncio.wait_for(self.process.stdout.readline(), 5)


def run_states(state_directory: Path) -> dict[str, str]:
    """只读取本轮独立状态目录的持久终态，不根据终端回显判断完成。"""
    database = state_directory / "history/runtime.db"
    if not database.is_file():
        return {}
    with sqlite3.connect(database) as connection:
        if not connection.execute("SELECT name FROM sqlite_master WHERE name='run_snapshots'").fetchone():
            return {}
        rows = connection.execute("SELECT run_id, status FROM run_snapshots").fetchall()
    states: dict[str, str] = {}
    for run_id, status in rows:
        if not isinstance(run_id, str) or not isinstance(status, str):
            raise ValueError("Unexpected run identity")
        states[run_id] = status
    return states


def completed_run(state_directory: Path, previous: set[str]) -> tuple[str, str] | None:
    """只接受此次新启动的终态，不把既有状态误报为本轮成功。"""
    finished = [(run_id, status) for run_id, status in run_states(state_directory).items()
                if run_id not in previous and status in {"completed", "failed", "cancelled", "interrupted"}]
    if len(finished) > 1:
        raise ValueError("Concurrent runs make this acceptance ambiguous")
    return finished[0] if finished else None


def tool_outcomes(state_directory: Path, previous: set[Path]) -> tuple[int, int]:
    """从真实 MCP 事件核对单元成功和失败次数，不接受模型自报结果。"""
    payload = TypeAdapter(dict[str, JsonValue])
    count = 0
    failures = 0
    for path in (state_directory / "sessions").rglob("*.jsonl"):
        if path in previous:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            entry = payload.validate_json(line)
            result = entry.get("payload")
            if not isinstance(result, dict):
                continue
            if entry.get("event") == "tool.failed":
                failures += 1
            if entry.get("event") != "tool.completed":
                continue
            if result.get("name") == "cua_repl_js" and result.get("ok") is True:
                count += 1
    return count, failures


async def run(directory: Path, repository: Path, state_directory: Path | None = None) -> None:
    """启动完整交互入口；只有模型可以提交 computer 输入，采样器只读夹具状态。"""
    directory.mkdir(parents=True, exist_ok=False)
    state_directory = state_directory or directory / "state"
    previous_runs = set(run_states(state_directory))
    previous_sessions = set((state_directory / "sessions").rglob("*.jsonl"))
    executable = repository / "tests/fixtures/cua_windows/bin/Release/net10.0-windows/Fixture.exe"
    process = await asyncio.create_subprocess_exec(
        str(executable), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    fixture = ControlledWindow(process)
    try:
        assert process.stdout is not None
        assert (await asyncio.wait_for(process.stdout.readline(), 10)).strip() == b"ready"
        assert (await fixture.exchange("activate")).strip() == b"ok"
        text = "CUA 视觉验收：平滑移动与输入正常"
        prompt = (
            f"进行非破坏性 computer 真实视觉验收。只操作标题 Desktop sidecar verification fixture、PID {process.pid} 的专用窗口。"
            "禁止使用 shell、exec、其他应用或发送消息。先按 computer-use 技能列窗、激活、观察，展示截图确认界面。"
            "然后通过 cua_repl.js 的 view.move(x, y, 1200) 在窗口客户区空白处做 12 次来回鼠标移动，每次 duration_ms=1200。"
            "每次输入前重新观察，坐标从实际截图确定，不要碰窗口边框。"
            "不要打印图片 Base64。之后单击 Increment counter 一次，观察确认 Count: 1。再点击 Text input，Ctrl+A，"
            f"输入完整文本『{text}』，观察并展示最终截图确认。所有桌面操作只能通过 cua_repl.js 的 computer SDK。"
            "如果用户按 Esc 退出则停止，禁止自动 reset 或重试失败输入。最后报告实际完成的移动次数、计数和文字。"
        )
        argv = [sys.executable, str(repository / "main.py"), "-c", "features.computer=true",
                "-c", "features.js_repl=true", prompt]
        terminal = await asyncio.create_subprocess_exec(
            *argv, cwd=repository,
            env={**os.environ, "PYTHONUTF8": "1", published.STATE_HOME_ENV: str(state_directory)},
        )
        try:
            started = time.monotonic()
            next_report = started
            result = None
            sample_count = 0
            maximum_visible = 0
            visible_handles: set[int] = set()
            interrupted = False
            hidden = False
            all_hidden = False
            payload = TypeAdapter(dict[str, JsonValue])
            with (directory / "overlay-samples.jsonl").open("x", encoding="utf-8") as samples:
                while time.monotonic() - started < 1200:
                    state = await fixture.exchange("overlays 0")
                    snapshot = payload.validate_json(state)
                    overlays = snapshot.get("overlays")
                    displays = snapshot.get("displays")
                    assert isinstance(overlays, list) and isinstance(displays, int) and displays > 0
                    all_hidden = not overlays
                    if len(overlays) == displays + 1:
                        handles: set[int] = set()
                        for item in overlays:
                            assert isinstance(item, dict)
                            handle = item.get("handle")
                            assert isinstance(handle, int)
                            handles.add(handle)
                        if not visible_handles:
                            visible_handles = handles
                        interrupted |= hidden or handles != visible_handles
                    elif visible_handles:
                        hidden = True
                    maximum_visible = max(maximum_visible, len(overlays))
                    samples.write(json.dumps({"elapsed": round(time.monotonic() - started, 3),
                                              "state": snapshot}) + "\n")
                    sample_count += 1
                    if time.monotonic() >= next_report:
                        result = completed_run(state_directory, previous_runs)
                        next_report = time.monotonic() + 5
                        if result is not None:
                            break
                    await asyncio.sleep(0.03)
            final_state = await fixture.exchange("state")
            (directory / "fixture-final.json").write_bytes(final_state)
            print("请使用 /exit 退出验收会话。", flush=True)
            exit_code = await asyncio.wait_for(terminal.wait(), 120)
            overlay_final = await fixture.exchange("overlays 0")
            (directory / "overlay-final.json").write_bytes(overlay_final)
            remaining = payload.validate_json(overlay_final)
            expected = payload.validate_json(final_state)
            cells, failures = tool_outcomes(state_directory, previous_sessions)
            passed = (result is not None and result[1] == "completed" and exit_code == 0
                      and cells > 0 and failures == 0 and bool(visible_handles) and not interrupted
                      and all_hidden
                      and remaining["allocated"] == [] and remaining["overlays"] == []
                      and expected["count"] == 1 and expected["text"] == text and not expected["held"])
            summary = {"entry": argv, "state_home": str(state_directory), "run": result, "exit_code": exit_code, "samples": sample_count,
                       "completed_cells": cells, "tool_failures": failures,
                       "maximum_visible_overlays": maximum_visible, "interrupted_overlay": interrupted,
                       "hidden_before_exit": all_hidden, "passed": passed,
                       "scope": "Real model + TUI; overlay sampling does not measure presented frame rate"}
            (directory / "result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(summary, ensure_ascii=True), flush=True)
            assert passed, summary
        finally:
            if terminal.returncode is None:
                terminal.kill()
                await terminal.wait()
    finally:
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.wait_for(process.communicate(), 5)
        except TimeoutError:
            process.kill()
            await process.communicate()


def main() -> None:
    """要求全新证据目录，保留当前用户配置并隔离运行状态。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--state-home", type=Path, help="复用指定状态根，以验收真实用户缓存和再次启动")
    arguments = parser.parse_args()
    asyncio.run(run(arguments.directory.resolve(), Path.cwd().resolve(),
                    arguments.state_home.resolve() if arguments.state_home else None))


if __name__ == "__main__":
    main()
