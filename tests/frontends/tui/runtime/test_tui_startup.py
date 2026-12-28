# -*- coding: utf-8 -*-

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from frontends.interaction.contracts import PromptContext
from frontends.tool_service import runtime as service_runtime
from agent.harness.process_lifecycle import ProcessLifecycle
from agent.ports.conversation import LocalSessionsPort
from frontends.tui.core.render import fragments_text
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.features import tool_service
from frontends.tui.session import loop
from agent.domain.policies import preset_permissions
from agent.application import TurnApplication
from agent.harness.sessions.owner import SessionRuntimeOwner


@pytest.fixture(autouse=True)
def frozen_environment_snapshot(monkeypatch) -> None:
    """固定 TUI 命令提交时捕获的环境事实。"""
    monkeypatch.setattr(
        loop,
        "capture_active_turn_environment",
        Mock(return_value={"snapshot_id": "envsnap_tui"}),
    )


@pytest.fixture(autouse=True)
def injected_turn_application(monkeypatch) -> None:
    """为 TUI 单测注入显式 Session runtime。"""
    monkeypatch.setattr(
        loop,
        "TurnApplication",
        lambda: TurnApplication(runtime_factory=SessionRuntimeOwner),
    )


@pytest.mark.anyio
async def test_query_is_consumed_while_runtime_download_is_active() -> None:
    runtime = TuiRuntime()
    release = asyncio.Event()
    started = asyncio.Event()
    state = {
        "stage": "downloading",
        "filename": "service.zip",
        "phase": 0.5,
        "done": 5,
        "total": 10,
        "speed": 2,
    }

    async def infrastructure() -> None:
        await runtime.begin_download_status(lambda: dict(state))
        started.set()
        await release.wait()
        state["stage"] = "done"
        await runtime.end_activity_status("download")

    infrastructure_task = runtime.start_background_task(
        infrastructure(),
        name="test infrastructure",
    )
    await started.wait()

    read_task = asyncio.create_task(runtime.read_message(PromptContext(
        model="test-model",
    )))
    runtime.screen.input.buffer.text = "what project is this?"
    runtime.submissions.accept_input(runtime.screen.input.buffer)

    assert await asyncio.wait_for(read_task, timeout=0.2) == "what project is this?"
    assert not infrastructure_task.done()
    assert fragments_text(runtime.document.fragments(width=80)).strip() == (
            "› what project is this?"
    )

    release.set()
    await infrastructure_task
    await runtime.activity.clear()


@pytest.mark.anyio
async def test_tui_loop_reads_query_while_preference_refresh_is_pending(
    monkeypatch,
) -> None:
    runtime = TuiRuntime()
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()

    async def monitor(_runtime, _host):
        await asyncio.Event().wait()

    class ApplicationStub(object):
        def emit(self, _view):
            return None

    class ApplicationHostStub(object):
        subscription = SimpleNamespace(current=None)
        frontend = SimpleNamespace(
            runtime=runtime,
            interaction=runtime,
            application=ApplicationStub(),
        )

        @staticmethod
        def configuration_service_url() -> str:
            return ""

        def __init__(self) -> None:
            self.lifecycle = ProcessLifecycle()
            self.attach = SimpleNamespace(
                has_pending_attachments=lambda: False,
                pending_attachments_snapshot=lambda: [],
            )
            self.settings = SimpleNamespace(
                permissions=preset_permissions("auto"),
                preference_config=lambda: {
                    "primary": {"model": "test-model"},
                },
                fresh_preferences=self.fresh_preferences,
            )

        async def fresh_preferences(self):
            refresh_started.set()
            await release_refresh.wait()
            return self.settings.preference_config()

    monkeypatch.setattr(loop, "monitor_exec_status", monitor)

    run_task = asyncio.create_task(loop.run_tui_loop(
        ApplicationHostStub(),
        protocol_client=Mock(spec=LocalSessionsPort),
        turn_runner=AsyncMock(),
    ))
    try:
        await refresh_started.wait()

        runtime.screen.input.buffer.text = "show this immediately"
        runtime.submissions.accept_input(runtime.screen.input.buffer)
        for _ in range(20):
            if runtime.document.blocks:
                break
            await asyncio.sleep(0)

        assert fragments_text(runtime.document.fragments(width=80)).strip() == (
            "› show this immediately"
        )
        assert not run_task.done()
    finally:
        release_refresh.set()
        run_task.cancel()
        await asyncio.gather(run_task, return_exceptions=True)
        await runtime.close()


@pytest.mark.anyio
async def test_service_runtime_activity_clears_without_settling() -> None:
    activity = SimpleNamespace(
        start_inbuild=AsyncMock(),
        stop=AsyncMock(),
    )
    host = SimpleNamespace(
        activity=activity,
        lifecycle=ProcessLifecycle(),
        service_runtime=SimpleNamespace(
            ensure_ready=AsyncMock(),
            start_keepalive=Mock(),
        ),
    )

    await service_runtime.start_service_runtime(host)

    activity.stop.assert_awaited_once_with("inbuild", settle=False)
    host.service_runtime.start_keepalive.assert_called_once_with()
