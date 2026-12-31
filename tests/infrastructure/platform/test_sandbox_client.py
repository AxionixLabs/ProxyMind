import asyncio
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from agent.capabilities import InMemoryProcessCapability
from agent.domain.approvals import (
    NetworkDecision,
    NetworkProtocol,
    NetworkTarget,
)
from infrastructure.config.paths import ApplicationLayout
from infrastructure.config.paths import resolve_application_layout
from infrastructure.platform.network import StaticNetworkPolicy
from infrastructure.platform.sandbox import (
    SandboxClient,
    SandboxOutcomeUnknown,
    SandboxProtocolError,
    SandboxProcess,
)
from infrastructure.update.kernel import kernel_resolver
from infrastructure.workspace.commands.sandbox_failures import SandboxToolFailure
from infrastructure.workspace.commands.sandbox_failures import map_sandbox_failure
from infrastructure.platform.process_sessions import (
    ProcessSession,
    ProcessSessionManager,
    ProcessSessionSpec,
)
from main import create_workspace_coding
from main import create_workspace_runtime
from tests.fixtures import public_identifiers as published
from protocol.eidos import client as native_api
from protocol.eidos.errors import TransportClosedError


@pytest.mark.anyio
@pytest.mark.parametrize("disconnect", [False, True])
async def test_control_receipt_after_process_exit(tmp_path, disconnect):
    """命令先退出时等待控制回执，真实断线仍需报告结果未知。"""
    runtime = AsyncMock()
    runtime.next_notification.side_effect = TransportClosedError()
    interrupted = asyncio.Event()
    exited = asyncio.Event()

    async def request(method, params, **kwargs):
        if method == "command/exec":
            await interrupted.wait()
            exited.set()
            return Mock(stdout="", stderr="", exit_code=1)
        assert method == "command/exec/write"
        interrupted.set()
        await exited.wait()
        runtime.close.assert_not_awaited()
        if disconnect:
            raise TransportClosedError("lost control receipt")

    runtime.request.side_effect = request
    client = SandboxClient(workspace_root=tmp_path, executable=Path(__file__), platform="darwin")
    with patch.object(native_api, "EidosClient", return_value=runtime):
        try:
            async with asyncio.timeout(2):
                process = await client.spawn(
                    argv=("test",), cwd=tmp_path, env={}, stdin_open=True, tty=True, sandbox_mode="read-only",
                )
                if disconnect:
                    with pytest.raises(SandboxOutcomeUnknown, match="lost control receipt"):
                        await client.control(process.pid, "interrupt", tty=True)
                else:
                    await client.control(process.pid, "interrupt", tty=True)
                assert await process.wait() == 1
                assert not process.execution_outcome_unknown
        finally:
            await client.close()
    runtime.close.assert_awaited_once()
    assert runtime.request.await_count == 2


@pytest.mark.anyio
@pytest.mark.parametrize("writable", [False, True])
async def test_windows_command_scratch_scope_and_terminal_error(tmp_path, writable):
    from protocol.eidos import errors
    from unittest.mock import AsyncMock
    runtime = AsyncMock()
    runtime.next_notification.side_effect = errors.TransportClosedError()
    observed = []

    def request(method, params, **kwargs):
        assert method == "command/exec"
        env = params["env"]
        if writable:
            scratch = Path(env["TEMP"])
            assert scratch.parent == tmp_path.resolve() and scratch.is_dir()
            assert env["TMP"] == env["TMPDIR"] == str(scratch)
            assert "Temp" not in env
            assert params["sandboxPolicy"]["excludeTmpdirEnvVar"] is True
            (scratch / "artifact").touch()
            observed.append(scratch)
            raise errors.InternalRpcError(-32603, "exec failed: sandbox error: command timed out")
        assert env == {"Temp": "original"}
        assert not list(tmp_path.iterdir())
        observed.append(None)
        raise errors.InternalRpcError(-32603, "exec failed: lost response")

    runtime.request.side_effect = request
    client = SandboxClient(workspace_root=tmp_path, executable=Path(__file__), platform="win32")
    with (
        patch.object(native_api, "KERNEL_VERSION", "1.2.3"),
        patch.object(native_api, "EidosClient", return_value=runtime) as connect,
    ):
        try:
            process = await client.spawn(
                argv=("pwsh",), cwd=tmp_path, env={"Temp": "original"}, stdin_open=False,
                sandbox_mode="workspace-write" if writable else "workspace-read",
            )
            assert await process.wait() != 0
        finally:
            await client.close()
    assert connect.call_args.args[0].expected_version == "1.2.3"
    assert len(observed) == 1
    assert process.timed_out is writable
    assert process.execution_outcome_unknown is not writable
    assert not list(tmp_path.iterdir())
    runtime.request.assert_called_once()


def test_native_coding_reuses_application_layout_for_sandbox_paths(tmp_path) -> None:
    layout = ApplicationLayout(
        mode="packaged",
        platform="darwin",
        executable=tmp_path / "Sample.app" / "Contents" / "MacOS" / published.COMMAND,
        root=tmp_path / "Sample.app" / "Contents" / "MacOS",
    )
    coding = create_workspace_coding(
        root=tmp_path / "workspace",
        application_layout=layout,
    )

    try:
        assert coding._process_sessions._sandbox_client is None
        sandbox_client = coding._process_sessions._require_sandbox()
        assert coding._process_sessions._require_sandbox() is sandbox_client
        assert sandbox_client.executable.__self__.resolver == kernel_resolver(layout)
        assert sandbox_client.executable.__self__.binary is None
        assert sandbox_client.platform == layout.platform
    finally:
        asyncio.run(coding.close())


def test_workspace_runtime_hydrates_persistent_network_rules(tmp_path) -> None:
    rules = tmp_path / published.DEFAULT_HOME / "rules"
    rules.mkdir(parents=True)
    (rules / "local.rules").write_text(
        'network_rule(host="api.example.com", protocol="https", decision="allow")\n'
        'network_rule(host="prompt.example.com", protocol="https", decision="prompt")\n'
        'network_rule(host="blocked.example.com", protocol="https", decision="forbidden")\n',
        encoding="utf-8",
    )
    policy = StaticNetworkPolicy()
    runtime = create_workspace_runtime(
        tmp_path,
        network_policy=policy,
    )
    try:
        assert policy.decide(NetworkTarget(
            "api.example.com",
            NetworkProtocol.HTTPS,
            443,
        )) is NetworkDecision.ALLOW
        for host in ("prompt.example.com", "blocked.example.com"):
            assert policy.decide(NetworkTarget(host, NetworkProtocol.HTTPS, 443)) is NetworkDecision.DENY
    finally:
        asyncio.run(runtime.close())


def test_network_enabled_does_not_create_managed_proxy(tmp_path) -> None:
    coding = create_workspace_coding(
        root=tmp_path,
        application_layout=None,
        network_access="enabled",
    )
    try:
        assert coding._process_sessions._network_proxy is None
    finally:
        asyncio.run(coding.close())


def test_composition_resolves_source_sandbox_layout_when_omitted(
    tmp_path,
    repository_root,
) -> None:
    """验证组合根为测试调用补齐源码布局而非由客户端猜测层级。"""
    coding = create_workspace_coding(
        root=tmp_path,
        application_layout=None,
        network_access="enabled",
    )
    layout = resolve_application_layout(
        entry_file=repository_root / "main.py",
        argv0="main.py",
    )
    try:
        client = coding._process_sessions._require_sandbox()
        assert client is not None
        assert client.executable.__self__.resolver == kernel_resolver(layout)
    finally:
        asyncio.run(coding.close())


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("control", "expected_reason"),
    (
        ("interrupt", "exec_interrupt_failed"),
        ("eof", "exec_stdin_closed"),
        ("terminate", "exec_terminate_failed"),
    ),
)
async def test_kernel_control_failures_return_stable_tool_reasons(
    tmp_path,
    monkeypatch,
    control: str,
    expected_reason: str,
) -> None:
    client = SandboxClient(
        workspace_root=tmp_path,
        executable=tmp_path / "eidos-server.exe",
        platform="win32",
    )

    monkeypatch.setattr(client, "control", AsyncMock(side_effect=SandboxProtocolError("synthetic failure")))
    process = SandboxProcess(client, "sandbox-failure")
    session = ProcessSession(
        session_id="exec_failure",
        spec=ProcessSessionSpec(
            command="failure",
            args=("failure",),
            cwd=str(tmp_path),
            display_cwd=str(tmp_path),
            runtime={},
            origin="test",
            timeout_sec=30,
            idle_timeout_sec=30,
            tty=True,
        ),
        process=process,
    )
    manager = ProcessSessionManager(sandbox_factory=lambda: client)

    manager.sessions[session.session_id] = session
    try:
        with pytest.raises(SandboxProtocolError) as error:
            await manager.apply(session, control=control)
        failure = map_sandbox_failure(error.value, control=control)
        assert isinstance(failure, SandboxToolFailure)
        assert failure.reason == expected_reason
        assert failure.backend_code == "synthetic failure"
        assert failure.stage == "control"
    finally:
        manager.remove(session.session_id)
        process.finish(-1)
        await manager.close()


def test_unknown_control_outcome_is_not_downgraded_to_control_failure() -> None:
    """验证控制请求失联时保留结果未知语义和不可重试事实。"""
    failure = map_sandbox_failure(
        SandboxOutcomeUnknown("kernel exited during terminate"),
        control="terminate",
    )

    assert failure.reason == "execution_outcome_unknown"
    assert failure.stage == "control"
    assert failure.retryable is False


@pytest.mark.anyio
async def test_process_session_manager_owns_byte_output_snapshot(tmp_path) -> None:
    """验证字节输出、顺序记录和截断事实由会话管理器投影。"""
    client = SandboxClient(
        workspace_root=tmp_path,
        executable=tmp_path / "eidos-server.exe",
        platform="win32",
    )
    process = SandboxProcess(client, "sandbox-output")
    session = ProcessSession(
        session_id="exec_output",
        spec=ProcessSessionSpec(
            command="output",
            args=("output",),
            cwd=str(tmp_path),
            display_cwd=str(tmp_path),
            runtime={},
            origin="test",
            timeout_sec=30,
            idle_timeout_sec=30,
        ),
        process=process,
    )
    manager = ProcessSessionManager(sandbox_factory=lambda: client)
    encoded = "中文\n".encode("utf-8")

    await manager._record_output(session, "stdout", encoded[:2])
    await manager._record_output(session, "stdout", encoded[2:])
    await manager._record_output(session, "stderr", b"warning\n")
    await manager._finish_output_stream(session, "stdout")
    await manager._finish_output_stream(session, "stderr")

    snapshot = await manager.byte_output_snapshot(session)

    assert snapshot.stdout == encoded
    assert snapshot.stderr == b"warning\n"
    assert snapshot.stdout_dropped == 0
    assert snapshot.stderr_dropped == 0
    assert [
        (record.stream, record.data)
        for record in snapshot.output_records
    ] == [
        ("stdout", "中文".encode("utf-8")),
        ("stderr", b"warning"),
    ]


@pytest.mark.anyio
@pytest.mark.runtime_p0
async def test_exec_session_preserves_denial_output_after_prior_drain(
    tmp_path,
) -> None:
    """验证持久会话使用非消费输出快照识别文件读取拒绝。"""
    client = SandboxClient(
        workspace_root=tmp_path,
        executable=tmp_path / "eidos-server.exe",
        platform="win32",
    )
    command = "Get-Content -LiteralPath 'C:\\protected.txt'"
    process = SandboxProcess(client, "sandbox-denied")
    session = ProcessSession(
        session_id="exec_denied",
        spec=ProcessSessionSpec(
            command=command,
            args=(command,),
            cwd=str(tmp_path),
            display_cwd=str(tmp_path),
            runtime={"name": "pwsh", "sandbox_mode": "workspace-read"},
            origin="test",
            timeout_sec=30,
            idle_timeout_sec=30,
            sandbox_mode="workspace-read",
        ),
        process=process,
    )
    manager = ProcessSessionManager(sandbox_factory=lambda: client)
    manager.sessions[session.session_id] = session
    stderr = (
        "Get-Content: Access to the path 'C:\\protected.txt' is denied.\n"
    ).encode("utf-8")

    await manager._record_output(session, "stderr", stderr)
    await manager.drain(session, flush_pending=False)
    await manager._finish_output_stream(session, "stderr")
    process.finish(1)

    try:
        evidence = await manager.sandbox_denial_evidence(
            session, timed_out=False, execution_outcome_unknown=False,
        )
        assert evidence is not None
        assert evidence.evidence_code == "windows_powershell_path_access_denied"
        assert evidence.evidence_source == "inferred_output"
    finally:
        await manager.close()


@pytest.mark.anyio
async def test_process_session_manager_uses_injected_process_capability() -> None:
    """验证完整权限进程通过 capability 端口完成输出和回收。"""
    capability = InMemoryProcessCapability(
        stdout="capability output",
        stderr="capability warning",
    )
    manager = ProcessSessionManager(process_capability=capability)
    spec = ProcessSessionSpec(
        command="echo",
        args=("echo", "capability"),
        cwd=".",
        display_cwd=".",
        runtime={},
        origin="test",
        timeout_sec=30,
        idle_timeout_sec=30,
    )

    session = await manager.start(spec)
    await session.process.wait()
    snapshot = await manager.output_snapshot(
        session.session_id,
        max_output_chars=12000,
    )

    assert snapshot["status"] == "exited"
    assert snapshot["stdout"] == "capability output"
    assert snapshot["stderr"] == "capability warning"

    await manager.close()
    await capability.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("error", [
    SandboxOutcomeUnknown("lost response"),
    SandboxProtocolError("sandbox_spawn_failed", "CreateProcess failed"),
    RuntimeError("internal failure"),
])
async def test_sandbox_failure_never_falls_back_to_host(tmp_path, error):
    client = Mock(spawn=AsyncMock(side_effect=error), close=AsyncMock())
    capability = InMemoryProcessCapability()
    manager = ProcessSessionManager(sandbox_factory=lambda: client, process_capability=capability)
    try:
        with pytest.raises(type(error)):
            await manager.start(ProcessSessionSpec(
                command="probe", args=("probe",), cwd=str(tmp_path), display_cwd=".", runtime={},
                origin="test", timeout_sec=30, idle_timeout_sec=30, sandbox_mode="workspace-read",
            ))
        client.spawn.assert_awaited_once()
        assert not manager.sessions
    finally:
        await manager.close()
        await capability.aclose()
