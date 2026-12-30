# -*- coding: utf-8 -*-

"""验证 JavaScript REPL sidecar 的端到端协议与生命周期。

真实子进程测试需要通过 ZYRA_BIN 指定可信 Zyra，并预装支持 Node REPL 的 Sky。
运行条件见 docs/maintainer-guide.md 的执行边界。
"""

import asyncio
import json
import os
import re
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from mcp import types as mcp_types

from agent.application.tools.javascript import (
    _javascript_failure_result,
    _cua_repl_js_arguments,
    javascript_tools,
)
from agent.application.tools.coding_schemas import CUA_REPL_JS_INPUT_SCHEMA
from agent.application.tools.context import (
    NESTED_TOOL_DISPATCH_META_KEY,
    ToolHandlerContext,
)
from agent.application.tools.authorization import ExecutionAuthorizationError
from infrastructure.mcp.local_tool_registry import ToolRegistry
from infrastructure.mcp.local_tool_factory import build_client_tool_registry
from infrastructure.mcp.composite_session import CompositeToolSession
from infrastructure.mcp.nested_tool_results import _nested_tool_response
from main import create_javascript_provider
from agent.ports.capabilities import SandboxMode
from agent.ports.javascript import (
    JavaScriptExecution,
    JavaScriptExecutionError,
    JavaScriptExecutionPort,
    JavaScriptExecutionRequest,
    JavaScriptFailureKind,
    JavaScriptResetDisposition,
    NestedToolDispatch,
)
from infrastructure.sidecars.javascript.process import (
    STDERR_TAIL_MAX_BYTES,
    append_stderr_tail,
    stderr_tail_bytes,
)
from infrastructure.sidecars.javascript.protocol import FRAME_MAX_BYTES
from infrastructure.sidecars.javascript.provider import JavaScriptSidecarProvider
from agent.application.turns.context import (
    AgentContext,
    TurnContext,
)
from agent.harness.tools.client_calls import ClientToolCallRunner
from infrastructure.mcp.tool_execution import McpToolExecutionAdapter
from agent.application.config.settings import FeatureSettings
from agent.domain.policies import preset_permissions


@pytest.mark.parametrize("kind", [JavaScriptFailureKind.RUNTIME_ERROR, JavaScriptFailureKind.EXECUTION_TIMEOUT])
def test_javascript_failure_limits_model_diagnostics(kind: JavaScriptFailureKind) -> None:
    detail = "bad\x1b[2J" + "x" * 2000 + "\nprivate-stack"
    failure = _javascript_failure_result("cua_repl_js_execution_failed", JavaScriptExecutionError(kind, detail))
    summary = failure["data"]["error_summary"]
    assert summary.isprintable() and "bad" in summary and "truncated" in summary
    assert len(failure["text"]) < 1150 and "private-stack" not in summary
    assert failure["text"] == f"native coding failed: cua_repl_js_execution_failed · {summary}"
    assert failure["data"]["error"] == failure["data"]["failure_context"]["error"] == detail


@pytest.mark.parametrize("kind", [
    JavaScriptFailureKind.UNAVAILABLE, JavaScriptFailureKind.PROTOCOL_ERROR, JavaScriptFailureKind.CANCELLED,
])
def test_javascript_failure_keeps_host_diagnostics_private(kind: JavaScriptFailureKind) -> None:
    failure = _javascript_failure_result(
        "cua_repl_js_execution_failed", JavaScriptExecutionError(kind, "private-stderr"),
    )
    assert failure["text"] == "native coding failed: cua_repl_js_execution_failed"
    assert "error_summary" not in failure["data"]
    assert failure["data"]["error"] == failure["data"]["failure_context"]["error"] == "private-stderr"


async def _execute(
    provider: JavaScriptSidecarProvider,
    session_id: str,
    code: str,
    *,
    cwd: str | Path | None,
    timeout_ms: int,
    call_tool: NestedToolDispatch,
    access_mode: SandboxMode = "workspace-write",
) -> JavaScriptExecution:
    """使用公开具名请求调用测试中的 Sidecar Provider。"""
    return await provider.execute(
        request=JavaScriptExecutionRequest(
            session_id=session_id,
            code=code,
            cwd=os.fspath(cwd or provider.root),
            access_mode=access_mode,
            timeout_ms=timeout_ms,
        ),
        call_tool=call_tool,
    )


@pytest.mark.anyio
async def test_cua_repl_js_title_stays_in_host_arguments(tmp_path: Path) -> None:
    executor = AsyncMock(spec=JavaScriptExecutionPort, agent_id="local")
    executor.execute.return_value = JavaScriptExecution(output="")
    tool, reset = javascript_tools(executor)
    assert tool.input_schema["properties"]["title"]["type"] == "string"
    assert tool.input_schema["required"] == ["code"]
    assert "title" not in reset.input_schema["properties"]
    turn = TurnContext.create(
        agent=AgentContext.root("sid_test"), cid="cid_test", sid="sid_test", source="test",
        pref_config={}, cwd=str(tmp_path), permissions=preset_permissions("auto"), turn_id="turn_test",
    )
    runtime = ToolHandlerContext(session=AsyncMock(), turn_context=turn, pref_config={})
    code = "  const count = 1;\n"
    result = await tool.handler({"title": "  统计条目  ", "code": code, "timeout_ms": 0}, runtime)

    assert result.ok and result.args == {"title": "统计条目", "code": code, "timeout_ms": 0}
    assert result.data["output"] == "" and "统计条目" not in result.text
    executor.execute.assert_awaited_once()
    assert executor.execute.await_args.kwargs["request"] == JavaScriptExecutionRequest(
        session_id=turn.sid, code=code, cwd=turn.cwd,
        access_mode=turn.permissions.sandbox_mode, timeout_ms=0,
    )


def test_cua_repl_js_optional_title_keeps_the_closed_argument_contract() -> None:
    expected = {"code": "read()", "timeout_ms": 30_000}
    assert _cua_repl_js_arguments({"code": "read()"}) == expected
    assert _cua_repl_js_arguments({"code": "read()", "title": " \t\n"}) == expected
    for invalid in ({"title": None}, {"title": False}, {"title": 123}, {"label": "查看条目"}):
        with pytest.raises(ExecutionAuthorizationError) as failure:
            _cua_repl_js_arguments({"code": "read()", **invalid})
        assert failure.value.reason == "canonical_contract_invalid"


def test_cua_repl_js_timeout_contract_and_stderr_tail_match_upstream() -> None:
    assert _cua_repl_js_arguments({"code": "", "timeout_ms": 0})["timeout_ms"] == 0
    assert _cua_repl_js_arguments({"code": "", "timeout_ms": 180_000})[
        "timeout_ms"
    ] == 180_000
    assert CUA_REPL_JS_INPUT_SCHEMA["properties"]["timeout_ms"]["minimum"] == 0
    assert "maximum" not in CUA_REPL_JS_INPUT_SCHEMA["properties"]["timeout_ms"]

    lines = deque()
    append_stderr_tail(lines, "甲" * 400)
    for index in range(30):
        append_stderr_tail(lines, f"latest-{index}-" + "x" * 500)

    assert len(lines) <= 20
    assert stderr_tail_bytes(lines) <= STDERR_TAIL_MAX_BYTES
    assert lines[-1].startswith("latest-29-")


@pytest.mark.anyio
async def test_cua_repl_js_reports_interfaces_without_requesting_authority(tmp_path: Path) -> None:
    call_tool = AsyncMock(side_effect=AssertionError("Reading capabilities must not invoke a tool"))
    provider = JavaScriptSidecarProvider(tmp_path)
    try:
        result = await _execute(
            provider, "session:capabilities",
            "const caps = nodeRepl.capabilities; "
            "nodeRepl.write(JSON.stringify([Object.isFrozen(caps), caps.dynamicImport, "
            "caps.hostTool, caps.emitImage]));",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
            access_mode="read-only",
        )
        assert result.output == "[true,true,true,true]"
        assert not result.attachments
        call_tool.assert_not_awaited()
    finally:
        await provider.close()


@pytest.mark.anyio
async def test_cua_repl_js_persists_bindings_and_bridges_tools_and_images(
    tmp_path: Path,
) -> None:
    calls = []

    async def call_tool(name, arguments, call_id):
        calls.append((name, arguments, call_id))
        return {
            "type": "function_call_output",
            "call_id": call_id,
            "output": f"{name}:{arguments['value']}",
        }

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        first = await _execute(pool,
            "session:root",
            "const value = 4; console.log(value);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        process = pool._sessions["session:root"]._process
        second = await _execute(pool,
            "session:root",
            "console.log(value + 3); console.log((await host.tool('probe', {value: 8})).output);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        silent = await _execute(pool,
            "session:root",
            "await host.tool('probe', {value: 9});",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        explicit = await _execute(pool,
            "session:root",
            "await host.tool('probe', {value: 10}); console.log('explicit');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        multiple = await _execute(pool,
            "session:root",
            "await host.tool('probe', {value: 11}); "
            "await host.tool('probe', {value: 12});",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        assert pool._sessions["session:root"]._process is process
        image = await _execute(pool,
            "session:root",
            "await host.emitImage('data:image/png;base64,AA=='); console.log('sent');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert first.output == "4"
    assert second.output == "7\nprobe:8"
    assert calls[0][0:2] == ("probe", {"value": 8})
    assert silent.output == ""
    assert explicit.output == "explicit"
    assert multiple.output == ""
    assert image.output == "sent"
    assert image.attachments == ({
        "kind": "image",
        "mime_type": "image/png",
        "data_url": "data:image/png;base64,AA==",
        "detail": "high",
    },)


@pytest.mark.anyio
async def test_cua_repl_js_preserves_initialized_bindings_after_cell_error(
    tmp_path: Path,
) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        with pytest.raises(JavaScriptExecutionError, match="expected failure"):
            await _execute(pool,
                "sid-failed-cell",
                "const committedBeforeFailure = 9; throw new Error('expected failure');",
                cwd=tmp_path,
                timeout_ms=5000,
                call_tool=call_tool,
            )
        persisted = await _execute(pool,
            "sid-failed-cell",
            "console.log(committedBeforeFailure);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        with pytest.raises(JavaScriptExecutionError, match="Top-level static import"):
            await _execute(pool,
                "sid-failed-cell",
                "import fs from 'node:fs';",
                cwd=tmp_path,
                timeout_ms=5000,
                call_tool=call_tool,
            )
    finally:
        await pool.close()

    assert persisted.output == "9"


@pytest.mark.anyio
async def test_cua_repl_js_persists_complex_bindings_and_failed_cell_writes(
    tmp_path: Path,
) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        await _execute(pool,
            "sid-complex-bindings",
            "let mutable = 2; var legacy = 3; "
            "function double(value) { return value * 2; } "
            "class Box { constructor(value) { this.value = value; } } "
            "const {left, nested: {right}} = {left: 4, nested: {right: 5}};",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        updated = await _execute(pool,
            "sid-complex-bindings",
            "mutable += 10; legacy++; "
            "console.log(mutable, legacy, double(left), new Box(right).value);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        persisted_update = await _execute(pool,
            "sid-complex-bindings",
            "console.log(mutable, legacy);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )

        with pytest.raises(JavaScriptExecutionError, match="commit selected bindings"):
            await _execute(pool,
                "sid-complex-bindings",
                "let failedLet = 8; var failedVar = 9; "
                "function failedFunction() { return 10; } "
                "class FailedClass { static value() { return 11; } } "
                "const [failedLeft, ...failedRest] = [12, 13, 14]; "
                "futureAssigned = 15; var futureAssigned; "
                "for (var loopValue of [16]) { break; } "
                "throw new Error('commit selected bindings'); "
                "var unreachedVar = 17; "
                "function unreachedFunction() { return 18; } "
                "class UnreachedClass {}",
                cwd=tmp_path,
                timeout_ms=5000,
                call_tool=call_tool,
            )
        committed = await _execute(pool,
            "sid-complex-bindings",
            "console.log(failedLet, failedVar, failedFunction(), "
            "FailedClass.value(), failedLeft, failedRest.join(','), "
            "futureAssigned, loopValue); "
            "console.log(typeof unreachedVar, typeof unreachedFunction, "
            "typeof UnreachedClass);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert updated.output == "12 4 8 5"
    assert persisted_update.output == "12 4"
    assert committed.output == (
        "8 9 10 11 12 13,14 15 16\nundefined undefined undefined"
    )


@pytest.mark.anyio
async def test_cua_repl_js_sessions_are_isolated_and_reset_lazily(tmp_path: Path) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        assert (
            await pool.reset_session("sid-a")
            is JavaScriptResetDisposition.NOT_STARTED
        )
        assert pool._sessions == {}

        await _execute(pool,
            "sid-a",
            "const sessionValue = 41;",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        isolated = await _execute(pool,
            "sid-b",
            "console.log(typeof sessionValue);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )

        session = pool._sessions["sid-a"]
        process = session._process.process
        assert process is not None
        assert (
            await pool.reset_session("sid-a")
            is JavaScriptResetDisposition.RESET
        )
        assert session._process.process is None
        assert process.returncode is not None

        restarted = await _execute(pool,
            "sid-a",
            "console.log(typeof sessionValue);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert isolated.output == "undefined"
    assert restarted.output == "undefined"


@pytest.mark.anyio
async def test_cua_repl_js_serializes_same_session_without_blocking_other_sessions(
    tmp_path: Path,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def blocking_tool(name, arguments, call_id):
        assert name == "wait"
        assert arguments == {}
        started.set()
        await release.wait()
        return {
            "type": "function_call_output",
            "call_id": call_id,
            "output": "released",
        }

    async def unexpected_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        running = asyncio.create_task(_execute(pool,
            "sid-serialized",
            "const serialValue = 41; await host.tool('wait', {});",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=blocking_tool,
        ))
        await asyncio.wait_for(started.wait(), timeout=2)

        queued = asyncio.create_task(_execute(pool,
            "sid-serialized",
            "console.log(serialValue + 1);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=unexpected_tool,
        ))
        await asyncio.sleep(0)
        resetting = asyncio.create_task(pool.reset_session("sid-serialized"))

        independent = await asyncio.wait_for(_execute(pool,
            "sid-independent",
            "console.log('independent');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=unexpected_tool,
        ), timeout=2)
        assert not queued.done()
        assert not resetting.done()

        release.set()
        first, second, reset = await asyncio.gather(running, queued, resetting)
        after_reset = await _execute(pool,
            "sid-serialized",
            "console.log(typeof serialValue);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=unexpected_tool,
        )
    finally:
        release.set()
        await pool.close()

    assert independent.output == "independent"
    assert first.output == ""
    assert second.output == "42"
    assert reset is JavaScriptResetDisposition.RESET
    assert after_reset.output == "undefined"


@pytest.mark.anyio
async def test_cua_repl_js_close_session_only_closes_target(tmp_path: Path) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        await _execute(pool,
            "sid-a",
            "const valueA = 1;",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        await _execute(pool,
            "sid-b",
            "const valueB = 2;",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )

        assert await pool.close_session("sid-a") is None
        preserved = await _execute(pool,
            "sid-b",
            "console.log(valueB);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        recreated = await _execute(pool,
            "sid-a",
            "console.log(typeof valueA);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert preserved.output == "2"
    assert recreated.output == "undefined"


@pytest.mark.anyio
async def test_cua_repl_js_waits_for_unawaited_tool_calls(tmp_path: Path) -> None:
    completed = asyncio.Event()

    async def call_tool(name, arguments, call_id):
        await asyncio.sleep(0.05)
        completed.set()
        return {
            "type": "function_call_output",
            "call_id": call_id,
            "output": f"{name}:{arguments['value']}",
        }

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        result = await _execute(pool,
            "sid-unawaited",
            "void host.tool('probe', {value: 8}); console.log('cell-complete');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert result.output == "cell-complete"
    assert completed.is_set()


@pytest.mark.anyio
async def test_cua_repl_js_timeout_resets_kernel(tmp_path: Path) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        with pytest.raises(JavaScriptExecutionError, match="timed out; kernel reset"):
            await _execute(pool,
                "session:root",
                "await new Promise(() => {});",
                cwd=tmp_path,
                timeout_ms=50,
                call_tool=call_tool,
            )
        recovered = await _execute(pool,
            "session:root",
            "console.log(typeof value, 'recovered');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert recovered.output == "undefined recovered"


@pytest.mark.anyio
async def test_cua_repl_js_zero_timeout_resets_kernel(tmp_path: Path) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        await _execute(pool,
            "sid-zero-timeout",
            "const beforeTimeout = 1;",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        with pytest.raises(JavaScriptExecutionError, match="timed out; kernel reset"):
            await _execute(pool,
                "sid-zero-timeout",
                "console.log(beforeTimeout);",
                cwd=tmp_path,
                timeout_ms=0,
                call_tool=call_tool,
            )
        recovered = await _execute(pool,
            "sid-zero-timeout",
            "console.log(typeof beforeTimeout);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert recovered.output == "undefined"


@pytest.mark.anyio
async def test_cua_repl_js_reads_output_frames_larger_than_default_stream_limit(
    tmp_path: Path,
) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        result = await _execute(pool,
            "sid-large-frame",
            "console.log('x'.repeat(100000));",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        recovered = await _execute(pool,
            "sid-large-frame",
            "console.log('recovered');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert len(result.output) == 100000
    assert FRAME_MAX_BYTES > len(result.output)
    assert recovered.output == "recovered"


@pytest.mark.anyio
async def test_cua_repl_js_matches_module_and_local_import_rules(
    tmp_path: Path,
) -> None:
    module_path = tmp_path / "local-value.mjs"
    module_path.write_text("export const value = 1;\n", encoding="utf-8")

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        first = await _execute(pool,
            "sid-imports",
            "const firstLocal = await import('./local-value.mjs'); "
            "console.log(typeof process, firstLocal.value, "
            "typeof (await import('node:fs')).readFile);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        for specifier in (
            "node:process",
            "child_process",
            "node:child_process",
            "worker_threads",
            "node:worker_threads",
        ):
            with pytest.raises(
                JavaScriptExecutionError,
                match=re.escape(
                    f'Importing module "{specifier}" is not allowed in cua_repl.js'
                ),
            ):
                await _execute(pool,
                    "sid-imports",
                    f"await import({json.dumps(specifier)});",
                    cwd=tmp_path,
                    timeout_ms=5000,
                    call_tool=call_tool,
                )

        module_path.write_text("export const value = 2;\n", encoding="utf-8")
        reloaded = await _execute(pool,
            "sid-imports",
            "console.log((await import('./local-value.mjs')).value);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert first.output == "undefined 1 function"
    assert reloaded.output == "2"


@pytest.mark.anyio
async def test_cua_repl_js_resolves_nested_files_packages_and_module_boundaries(
    tmp_path: Path,
) -> None:
    nested_path = tmp_path / "nested.mjs"
    nested_path.write_text("export const nested = 4;\n", encoding="utf-8")
    (tmp_path / "entry.mjs").write_text(
        "import {nested} from './nested.mjs'; export const combined = nested + 1;\n",
        encoding="utf-8",
    )
    (tmp_path / "data.json").write_text('{"value": 1}\n', encoding="utf-8")
    (tmp_path / "module-directory").mkdir()

    package_root = tmp_path / "node_modules" / "repl-fixture"
    package_root.mkdir(parents=True)
    (package_root / "package.json").write_text(json.dumps({
        "name": "repl-fixture",
        "type": "module",
        "exports": {
            ".": "./index.js",
            "./feature": "./feature.js",
        },
    }), encoding="utf-8")
    (package_root / "index.js").write_text(
        "export const packageValue = 6;\n",
        encoding="utf-8",
    )
    (package_root / "feature.js").write_text(
        "export const featureValue = 7;\n",
        encoding="utf-8",
    )

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        resolved = await _execute(pool,
            "sid-module-boundaries",
            "const entry = await import('./entry.mjs'); "
            f"const fileModule = await import({json.dumps(nested_path.as_uri())}); "
            "const packageModule = await import('repl-fixture'); "
            "const feature = await import('repl-fixture/feature'); "
            "console.log(entry.combined, fileModule.nested, "
            "packageModule.packageValue, feature.featureValue, "
            "import.meta.main, import.meta.resolve('./entry.mjs').startsWith('file:'));",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        with pytest.raises(
            JavaScriptExecutionError,
            match="Directory imports are not supported",
        ):
            await _execute(pool,
                "sid-module-boundaries",
                "await import('./module-directory');",
                cwd=tmp_path,
                timeout_ms=5000,
                call_tool=call_tool,
            )
        with pytest.raises(
            JavaScriptExecutionError,
            match="Only .js and .mjs files are supported",
        ):
            await _execute(pool,
                "sid-module-boundaries",
                "await import('./data.json');",
                cwd=tmp_path,
                timeout_ms=5000,
                call_tool=call_tool,
            )
        with pytest.raises(JavaScriptExecutionError, match="Unsupported import specifier"):
            await _execute(pool,
                "sid-module-boundaries",
                "await import('https://example.com/module.js');",
                cwd=tmp_path,
                timeout_ms=5000,
                call_tool=call_tool,
            )
    finally:
        await pool.close()

    assert resolved.output == "5 4 6 7 true true"


@pytest.mark.anyio
async def test_cua_repl_js_enforces_filesystem_access_mode(tmp_path: Path) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    outside_path = tmp_path.parent / "js-repl-outside-denied.txt"
    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        workspace = await _execute(pool,
            "sid-permissions",
            "const fs = await import('node:fs'); "
            "fs.writeFileSync('./inside.txt', 'ok'); "
            f"try {{ fs.writeFileSync({json.dumps(str(outside_path))}, 'blocked'); }} "
            "catch (error) { console.log(error.code); } "
            "const permissionBinding = 1;",
            cwd=tmp_path,
            access_mode="workspace-write",
            timeout_ms=5000,
            call_tool=call_tool,
        )
        read_only = await _execute(pool,
            "sid-permissions",
            "const fs = await import('node:fs'); "
            "try { fs.writeFileSync('./read-only-denied.txt', 'blocked'); } "
            "catch (error) { console.log(error.code); } "
            "fs.writeFileSync(host.tmpDir + '/scratch.txt', 'ok'); "
            "console.log(typeof permissionBinding, fs.existsSync(host.tmpDir + '/scratch.txt'));",
            cwd=tmp_path,
            access_mode="read-only",
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert workspace.output == "ERR_ACCESS_DENIED"
    assert read_only.output == "ERR_ACCESS_DENIED\nundefined true"
    assert (tmp_path / "inside.txt").read_text(encoding="utf-8") == "ok"
    assert not (tmp_path / "read-only-denied.txt").exists()
    assert not outside_path.exists()


@pytest.mark.anyio
async def test_cua_repl_js_persisted_helpers_require_an_active_cell(tmp_path: Path) -> None:
    calls = []

    async def call_tool(name, arguments, call_id):
        calls.append((name, arguments, call_id))
        return {
            "type": "function_call_output",
            "call_id": call_id,
            "output": f"{name}:{arguments['value']}",
        }

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        await _execute(pool,
            "sid-helper",
            "const savedTool = host.tool; "
            "globalThis.lateToolError = 'pending'; "
            "setTimeout(() => savedTool('late', {value: 1})"
            ".catch(error => { lateToolError = error.message; }), 10);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        result = await _execute(pool,
            "sid-helper",
            "await new Promise(resolve => setTimeout(resolve, 50)); "
            "console.log((await savedTool('active', {value: 2})).output); "
            "console.log(lateToolError);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert result.output == "active:2\ncua_repl.js exec context not found"
    assert [(name, arguments) for name, arguments, _ in calls] == [
        ("active", {"value": 2}),
    ]


@pytest.mark.anyio
async def test_cua_repl_js_uncaught_async_error_restarts_kernel(tmp_path: Path) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        await _execute(pool,
            "sid-fatal",
            "const doomed = 1; setTimeout(() => { throw new Error('fatal'); }, 10);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        session = pool._sessions["sid-fatal"]
        process = session._process.process
        assert process is not None
        await asyncio.wait_for(process.wait(), timeout=2)
        recovered = await _execute(pool,
            "sid-fatal",
            "console.log(typeof doomed);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert recovered.output == "undefined"


@pytest.mark.anyio
async def test_cua_repl_js_cancellation_resets_kernel(tmp_path: Path) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        running = asyncio.create_task(_execute(pool,
            "session:root",
            "await new Promise(() => {});",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        ))
        await asyncio.sleep(0.05)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

        recovered = await _execute(pool,
            "session:root",
            "console.log('recovered');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert recovered.output == "recovered"


@pytest.mark.anyio
async def test_cua_repl_js_recovers_after_kernel_exit(tmp_path: Path) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        await _execute(pool,
            "sid-exit",
            "const oldValue = 1;",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        session = pool._sessions["sid-exit"]
        process = session._process.process
        assert process is not None
        process.kill()
        await process.wait()

        recovered = await _execute(pool,
            "sid-exit",
            "console.log(typeof oldValue, 'recovered');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert recovered.output == "undefined recovered"


@pytest.mark.anyio
async def test_cua_repl_js_kernel_exit_waits_for_started_tool_calls(tmp_path: Path) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def call_tool(name, arguments, call_id):
        started.set()
        await release.wait()
        return {
            "type": "function_call_output",
            "call_id": call_id,
            "output": "finished",
        }

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        running = asyncio.create_task(_execute(pool,
            "sid-exit-tool",
            "await host.tool('slow', {});",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        ))
        await asyncio.wait_for(started.wait(), timeout=2)
        session = pool._sessions["sid-exit-tool"]
        process = session._process.process
        assert process is not None
        process.kill()
        await process.wait()
        await asyncio.sleep(0)
        assert not running.done()

        release.set()
        with pytest.raises(JavaScriptExecutionError, match="kernel exited unexpectedly"):
            await asyncio.wait_for(running, timeout=2)
    finally:
        release.set()
        await pool.close()


def _nested_dispatch_meta(session, turn, *names):
    runner = ClientToolCallRunner(
        session=session,
        presentation=AsyncMock(),
        tools=[{"name": name, "meta": {"service": True, "script_visible": True}} for name in names],
        pref_config={},
        tool_execution=McpToolExecutionAdapter(),
        activity=AsyncMock(),
        effect_journal=AsyncMock(),
    )

    async def dispatch(tool_name, arguments, call_id):
        return await runner._execute_nested_tool(
            turn, tool_name=tool_name, arguments=arguments, call_id=call_id,
        )

    return {NESTED_TOOL_DISPATCH_META_KEY: dispatch}


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["shell", "shell_command", "exec_command", "write_stdin", "view_image"])
@pytest.mark.parametrize("preset", ["read-only", "full-access"])
async def test_kernel_tools_cannot_be_reissued_by_host_js(tmp_path: Path, name: str, preset: str) -> None:
    javascript = create_javascript_provider(workspace_root=tmp_path, application_layout=None)
    registry = build_client_tool_registry(javascript=javascript, features=FeatureSettings(computer=False))
    session = CompositeToolSession(client_registry=registry)
    turn = TurnContext.create(
        agent=AgentContext.root("sid_root"), cid="cid_root", sid="sid_root", source="test",
        pref_config={}, cwd=str(tmp_path), permissions=preset_permissions(preset), turn_id="turn_root",
    )
    dispatch = AsyncMock()
    try:
        result = await session.call_tool(
            "cua_repl_js", {"code": f"await host.tool('{name}', {{}})"}, call_id="js",
            meta={NESTED_TOOL_DISPATCH_META_KEY: dispatch}, turn_context=turn, pref_config={},
        )
        assert result.isError
        dispatch.assert_not_awaited()
    finally:
        await javascript.close()


def test_cua_repl_js_function_bridge_preserves_mixed_image_content() -> None:
    result = mcp_types.CallToolResult(
        content=[
            mcp_types.TextContent(type="text", text="image note"),
            mcp_types.ImageContent(
                type="image",
                data="AA==",
                mimeType="image/png",
                _meta={"repl/imageDetail": "low"},
            ),
        ],
        isError=False,
    )

    response = _nested_tool_response(result, call_id="call-mixed")

    assert response == {
        "type": "function_call_output",
        "call_id": "call-mixed",
        "data": {},
        "output": [
            {"type": "input_text", "text": "image note"},
            {
                "type": "input_image",
                "image_url": "data:image/png;base64,AA==",
                "detail": "low",
            },
        ],
    }


@pytest.mark.anyio
async def test_cua_repl_js_mcp_bridge_preserves_type_and_image_rules(
    tmp_path: Path,
) -> None:

    class ServiceSession:
        async def call_tool(self, name, arguments, **kwargs):
            _ = arguments, kwargs
            content = [
                mcp_types.ImageContent(
                    type="image",
                    data="AA==",
                    mimeType="image/png",
                ),
            ]
            if name == "mixed_mcp":
                content.insert(0, mcp_types.TextContent(
                    type="text",
                    text="image note",
                ))
            return mcp_types.CallToolResult(content=content, isError=False)

    javascript = create_javascript_provider(
        workspace_root=tmp_path,
        application_layout=None,
    )
    registry = ToolRegistry(javascript_tools(javascript))
    session = CompositeToolSession(
        service_session=ServiceSession(),
        client_registry=registry,
    )
    turn = TurnContext.create(
        agent=AgentContext.root("sid_mcp_image"),
        cid="cid_mcp_image",
        sid="sid_mcp_image",
        source="test",
        pref_config={},
        cwd=str(tmp_path),
        permissions=preset_permissions("full-access"),
        turn_id="turn_mcp_image",
    )
    meta = _nested_dispatch_meta(session, turn, "mixed_mcp", "image_mcp")
    try:
        with_no_dispatch = await session.call_tool(
            "cua_repl_js",
            {"code": "await host.tool('mixed_mcp', {});", "timeout_ms": 5000},
            call_id="call_without_dispatch",
            turn_context=turn,
            pref_config={},
        )
        assert with_no_dispatch.isError
        assert "nested tool dispatch is unavailable" in str(with_no_dispatch.structuredContent)
        mixed = await session.call_tool(
            "cua_repl_js",
            {
                "code": (
                    "const mixed = await host.tool('mixed_mcp', {}); "
                    "console.log(mixed.type, mixed.output.content.length); "
                    "try { await host.emitImage(mixed); } "
                    "catch (error) { console.log(error.message); }"
                ),
                "timeout_ms": 5000,
            },
            call_id="call_mixed_mcp",
            meta=meta,
            turn_context=turn,
            pref_config={},
        )
        image = await session.call_tool(
            "cua_repl_js",
            {
                "code": "await host.emitImage(await host.tool('image_mcp', {}));",
                "timeout_ms": 5000,
            },
            call_id="call_image_mcp",
            meta=meta,
            turn_context=turn,
            pref_config={},
        )
    finally:
        await javascript.close()

    mixed_output = mixed.structuredContent["data"]["output"]
    assert "mcp_tool_call_output 2" in mixed_output
    assert "does not accept mixed text and image content" in mixed_output
    assert mixed.structuredContent["attachments"] == []
    assert image.structuredContent["data"]["output"] == ""
    assert image.structuredContent["attachments"] == [{
        "kind": "image",
        "mime_type": "image/png",
        "data_url": "data:image/png;base64,AA==",
        "detail": "high",
    }]


@pytest.mark.anyio
async def test_cua_repl_js_emits_byte_and_multiple_images(tmp_path: Path) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        result = await _execute(pool,
            "sid-images",
            "const savedEmitImage = host.emitImage; "
            "await savedEmitImage({bytes: new Uint8Array([1, 2]), "
            "mimeType: 'image/png', detail: 'original'}); "
            "await host.emitImage('DATA:image/jpeg;base64,AA==');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        persisted = await _execute(pool,
            "sid-images",
            "await savedEmitImage('data:image/webp;base64,AA==');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        with pytest.raises(JavaScriptExecutionError, match="does not accept mixed text and image"):
            await _execute(pool,
                "sid-images",
                "await host.emitImage({type: 'function_call_output', output: ["
                "{type: 'input_text', text: 'caption'}, "
                "{type: 'input_image', image_url: 'data:image/png;base64,AA=='}]});",
                cwd=tmp_path,
                timeout_ms=5000,
                call_tool=call_tool,
            )
    finally:
        await pool.close()

    assert result.attachments == (
        {
            "kind": "image",
            "mime_type": "image/png",
            "data_url": "data:image/png;base64,AQI=",
            "detail": "original",
        },
        {
            "kind": "image",
            "mime_type": "image/jpeg",
            "data_url": "DATA:image/jpeg;base64,AA==",
            "detail": "high",
        },
    )
    assert persisted.attachments[0]["mime_type"] == "image/webp"


@pytest.mark.anyio
async def test_cua_repl_js_waits_for_unawaited_image_and_tracks_errors(
    tmp_path: Path,
) -> None:

    async def call_tool(name, arguments, call_id):
        raise AssertionError((name, arguments, call_id))

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        emitted = await _execute(pool,
            "sid-background-image",
            "void host.emitImage('data:image/png;base64,AA=='); "
            "console.log('cell-complete');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        with pytest.raises(JavaScriptExecutionError, match="expected non-empty bytes"):
            await _execute(pool,
                "sid-background-image",
                "void host.emitImage({bytes: new Uint8Array(), mimeType: 'image/png'}); "
                "console.log('unreachable');",
                cwd=tmp_path,
                timeout_ms=5000,
                call_tool=call_tool,
            )
        caught = await _execute(pool,
            "sid-background-image",
            "try { await host.emitImage({bytes: new Uint8Array(), "
            "mimeType: 'image/png'}); } "
            "catch (error) { console.log(error.message); } "
            "console.log('cell-complete');",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
    finally:
        await pool.close()

    assert emitted.output == "cell-complete"
    assert emitted.attachments == ({
        "kind": "image",
        "mime_type": "image/png",
        "data_url": "data:image/png;base64,AA==",
        "detail": "high",
    },)
    assert "expected non-empty bytes" in caught.output
    assert "cell-complete" in caught.output
    assert caught.attachments == ()


@pytest.mark.anyio
async def test_cua_repl_js_only_attaches_explicit_valid_images(tmp_path: Path) -> None:

    async def call_tool(name, arguments, call_id):
        return {
            "type": "function_call_output",
            "call_id": call_id,
            "output": [{
                "type": "input_image",
                "image_url": "data:image/png;base64,AA==",
            }],
        }

    pool = JavaScriptSidecarProvider(tmp_path)
    try:
        tool_only = await _execute(pool,
            "sid-explicit-image",
            "const imageResult = await host.tool('image', {}); console.log(imageResult.type);",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        image_only = await _execute(pool,
            "sid-explicit-image",
            "await host.tool('image', {});",
            cwd=tmp_path,
            timeout_ms=5000,
            call_tool=call_tool,
        )
        with pytest.raises(JavaScriptExecutionError, match="only accepts data URLs"):
            await _execute(pool,
                "sid-explicit-image",
                "void host.emitImage('https://example.com/image.png');",
                cwd=tmp_path,
                timeout_ms=5000,
                call_tool=call_tool,
            )
    finally:
        await pool.close()

    assert tool_only.output == "function_call_output"
    assert tool_only.attachments == ()
    assert image_only.output == ""
    assert image_only.attachments == ()
