"""在验收专用窗口内串行验证实际脚本、审批、原生输入和窗口回读。"""
import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

from agent.application.approvals.models import ApprovalOutcome
from agent.application.tools.computer import computer_tools
from agent.application.tools.context import ToolHandlerContext
from agent.application.turns.context import (
    AgentContext,
    TurnContext,
)
from agent.domain.policies import preset_permissions
from agent.harness.sessions.desktop import DesktopRuntime
from agent.ports import desktop_contract as wire
from agent.ports.approvals import ApprovalCoordinatorPort
from agent.ports.mcp_session import McpSessionPort
from agent.protocol.json_value import (
    ThawedJsonValue,
    thaw_object,
)
from infrastructure.sidecars.desktop.session import create_desktop_session
from infrastructure.sidecars.javascript.bundle import JavaScriptBundle
from infrastructure.sidecars.javascript.session import JavaScriptSidecarSession
from infrastructure.update.sky_manifest import (
    ENTRY,
    NODE,
)
from infrastructure.update.zyra import (
    Receipt,
    native_target,
)


def verify_bundle(root: Path) -> JavaScriptBundle:
    """用测试构建输出替代发行安装器，仍校验完整清单和文件。"""
    return JavaScriptBundle.from_verified(Receipt(
        component="sky", target=native_target(), version="0.1.0",
        manifestSha256=hashlib.sha256((root / "manifest.json").read_bytes()).hexdigest(),
        root=str(root), entry=str(root / ENTRY), node=str(root / NODE),
    ))


async def exchange(process: asyncio.subprocess.Process, command: str) -> bytes:
    """读取夹具自己的状态，不采信操作回执代替独立读回。"""
    assert process.stdin is not None and process.stdout is not None
    if command:
        process.stdin.write(command.encode("ascii") + b"\n")
        await process.stdin.drain()
    return (await asyncio.wait_for(process.stdout.readline(), 15)).strip()


async def exercise(driver: Path, root: Path, work: Path, fixture: asyncio.subprocess.Process) -> None:
    """每次调用都走生产工具，测试决策只能批准刚创建的专用窗口。"""
    mac = sys.platform == "darwin"
    title = "CUA macOS Fixture" if mac else "Desktop sidecar verification fixture"
    session = await create_desktop_session(driver)
    runtime = DesktopRuntime(AsyncMock(return_value=session))
    js = JavaScriptSidecarSession(cwd=work, session_id="native-test", access_mode="workspace-write",
                                  installer=work / "unused")
    turn = TurnContext.create(agent=AgentContext.root("sid_test"), cid="cid_test", sid="sid_test", source="test",
                              pref_config={}, cwd=str(work), permissions=preset_permissions("auto"), turn_id="turn_test")
    coordinator = AsyncMock(spec=ApprovalCoordinatorPort)
    coordinator.request_outcome.return_value = ApprovalOutcome.create("accept", source="user", reason="user")
    keys = wire.MACOS_KEYS if mac else wire.KEYS
    tool = computer_tools(runtime, approval_coordinator=coordinator, allowed_keys=keys)[0]
    calls: list[str] = []
    allowed: set[str] = set()

    async def dispatch(name: str, args: dict[str, ThawedJsonValue], call_id: str) -> dict[str, ThawedJsonValue]:
        """只将当前测试窗口提交给脚本，拒绝其他目标和未计划动作。"""
        assert name == "computer" and fixture.returncode is None
        action = args["action"]
        assert isinstance(action, str) and action in {"list_windows", "activate", "observe", "invoke", "click", "set_value"}
        assert action == "list_windows" or args.get("window") in allowed
        calls.append(action)
        result = await tool.handler(args, ToolHandlerContext(Mock(spec=McpSessionPort), turn, {}, call_id=call_id))
        data = thaw_object(result.data, field_name="desktop")
        if not result.ok:
            raise RuntimeError(f"{action}: {data.get('error')}")
        if action == "list_windows":
            windows = data["windows"]
            assert isinstance(windows, list)
            matches = [row for row in windows if isinstance(row, dict) and row["pid"] == fixture.pid and row["title"] == title]
            assert len(matches) <= 1
            allowed.clear()
            if matches:
                ref = matches[0]["window"]
                assert isinstance(ref, str)
                allowed.add(ref)
            data["windows"] = list(matches)
        return {"data": data}

    async def cursor() -> tuple[float, float]:
        """用独立窗口读取系统鼠标位置，避免把驱动报告当成实测。"""
        if mac:
            overlay = json.loads(await exchange(fixture, f"overlays {session._process.pid}"))
            return overlay["cursorX"], overlay["cursorY"]
        x, y = json.loads(await exchange(fixture, "state"))["cursor"]
        return x, y

    async def run(code: str) -> str:
        """复用同一轮真实工作进程，禁止失败后换通道重试。"""
        result = await js.execute(code, timeout_ms=15000, computer_turn="turn_test", call_tool=dispatch)
        return result.output.strip()

    try:
        with patch("infrastructure.sidecars.javascript.process.resolve_bundle", return_value=verify_bundle(root)):
            for _ in range(20):
                if await run("var rows=await computer.listWindows();console.log(rows.length)") == "1":
                    break
                await asyncio.sleep(.15)
            assert allowed
            await run("computer.window(rows[0].ref)")
            if not mac:
                # 等待脚本进程启动完毕，再让专用窗口申请前台。前台丢失即停止。
                assert await exchange(fixture, "activate") == b"ok"
                await run("await computer.current().activate()")
                assert json.loads(await exchange(fixture, "state"))["foreground"]
            initial = await cursor()
            await run("""
                var target=await computer.current(), view=await target.observe({screenshot:true});
                var button=await view.getByRole("button",{name:"Increment counter"});
                var sent=await button.click();
                if(sent.delivery!=="submitted" || sent.effect!=="unverifiable") throw Error("receipt");
                var stale=false;
                try { await button.click() } catch(e) { stale=e.message.includes("Stale") }
                if(!stale) throw Error("replay");
                await target.waitFor({role:"button",name:"Increment counter",enabled:true},3);
            """)
            for _ in range(30):
                if json.loads(await exchange(fixture, "state"))["count"] == 1:
                    break
                await asyncio.sleep(.05)
            else:
                raise AssertionError("Button invocation did not reach the fixture")
            assert await cursor() == initial
            if not mac:
                assert json.loads(await exchange(fixture, "state"))["foreground"]
            await run("""
                await target.waitFor({stable:true},3);
                var frame=await target.observe({screenshot:true});
                var rect=(await frame.getByRole("button",{name:"Increment counter"})).bounds;
                await frame.click(Math.floor(rect.x+rect.width/2),Math.floor(rect.y+rect.height/2));
            """)
            await asyncio.sleep(.25)
            assert json.loads(await exchange(fixture, "state"))["count"] == 2
            assert await cursor() == initial
            await run("""
                var editor=await target.observe();
                var fields=await editor.find("textbox");
                var writable=fields.filter(f=>f.actions.includes("fill") && f.name!=="Other fixture text");
                if(writable.length!==1) throw Error("Expected one editable control");
                var field=writable[0];
                var readback=await field.fill("V1 输入");
                if(readback.effect!=="confirmed" || readback.verification!=="text") throw Error("readback");
            """)
            assert json.loads(await exchange(fixture, "state"))["text"] == "V1 输入"
            coordinator.request_outcome.return_value = ApprovalOutcome.create("decline", source="user", reason="user")
            assert await run("""
                try { await target.observe() } catch(e) { console.log(e.message.includes("approval_denied")) }
            """) == "true"
            assert coordinator.request_outcome.await_count == len(calls)
            expected = ([] if mac else ["activate"]) + ["invoke", "click", "set_value"]
            assert [v for v in calls if v not in ("observe", "list_windows")] == expected
            await exchange(fixture, "escape" if mac else "interrupt")
            await asyncio.sleep(.3)
            assert await session.end_activity() is True
    finally:
        await js.close()
        await runtime.close()
        await session.close()


async def main(driver: Path, root: Path, binary: Path) -> None:
    """建立唯一测试窗口，关闭后再验证新会话能获取驱动。"""
    with tempfile.TemporaryDirectory(prefix="desktop-v1-") as folder:
        fixture = await asyncio.create_subprocess_exec(
            str(binary), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
        try:
            ready = await exchange(fixture, "")
            assert ready == b"ready" or json.loads(ready)["ready"]
            await exercise(driver, root, Path(folder), fixture)
            # 仅终止当前验收创建的独立进程，重新获取同一测试窗口。
            probe = await create_desktop_session(driver)
            try:
                windows = await probe.list_windows()
                ref, = (w.reference for w in windows.windows if w.pid == fixture.pid)
                await probe.observe(ref, screenshot=False)
                probe._process.kill()
                await asyncio.wait_for(probe._process.wait(), 8)
            finally:
                await probe.close()
            replacement = await create_desktop_session(driver)
            try:
                rows = await replacement.list_windows()
                new_ref, = (w.reference for w in rows.windows if w.pid == fixture.pid)
                await replacement.observe(new_ref, screenshot=False)
            finally:
                await replacement.close()
        finally:
            if fixture.stdin:
                fixture.stdin.close()
            try:
                await asyncio.wait_for(fixture.communicate(), 8)
            finally:
                if fixture.returncode is None:
                    fixture.kill()
                    await fixture.wait()
        print("DESKTOP_V1_OK", flush=True)


if __name__ == "__main__":
    if not __debug__ or sys.platform not in ("win32", "darwin"):
        raise RuntimeError("Requires an interactive desktop and enabled assertions")
    asyncio.run(main(*(Path(path).resolve(strict=True) for path in sys.argv[1:])))
