import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from agent.domain.policies import preset_permissions
from agent.harness.sessions.desktop import DesktopRuntime
from agent.ports.desktop import (
    DesktopActivity,
    DesktopError,
    DesktopInput,
    DesktopMove,
    DesktopPoint,
    DesktopScope,
    DesktopSessionPort,
    DesktopWindows,
    ListDesktopWindows,
)


def scope(session: str = "root") -> DesktopScope:
    return DesktopScope(session, "/workspace", preset_permissions("auto"), DesktopActivity())


def native() -> AsyncMock:
    session = AsyncMock(spec=DesktopSessionPort)
    session.end_activity.return_value = False
    session.list_windows.return_value = DesktopWindows((), False)
    return session


@pytest.mark.anyio
async def test_lazy_reuse_scope_change_and_reset() -> None:
    sessions = [native() for _ in range(4)]
    factory = AsyncMock(side_effect=sessions)
    runtime = DesktopRuntime(factory)
    factory.assert_not_called()
    try:
        original = scope()
        await runtime.execute(original, ListDesktopWindows())
        await runtime.execute(original, ListDesktopWindows())
        assert factory.await_count == 1
        changed = replace(original, cwd="/other")
        await runtime.execute(changed, ListDesktopWindows())
        sessions[0].close.assert_awaited_once()
        changed = replace(changed, permissions=preset_permissions("full-access"))
        await runtime.execute(changed, ListDesktopWindows())
        sessions[1].close.assert_awaited_once()
        await runtime.reset_session("root", changed.activity)
        sessions[2].close.assert_awaited_once()
        await runtime.execute(changed, ListDesktopWindows())
        assert factory.await_count == 4
    finally:
        await runtime.close()
    sessions[3].close.assert_awaited_once()


@pytest.mark.anyio
async def test_activity_covers_calls_then_releases_only_the_turn() -> None:
    session = native()
    factory = AsyncMock(return_value=session)
    runtime = DesktopRuntime(factory)
    first, second = scope(), scope()
    try:
        await runtime.execute(first, ListDesktopWindows())
        await runtime.execute(first, ListDesktopWindows())
        session.end_activity.assert_not_called()
        with pytest.raises(DesktopError) as busy:
            await runtime.execute(second, ListDesktopWindows())
        assert busy.value.code == "desktop_busy"
        with pytest.raises(DesktopError) as other:
            await runtime.reset_session("root", second.activity)
        assert other.value.code == "desktop_busy"
        await first.activity.close()
        await runtime.execute(second, ListDesktopWindows())
        await first.activity.close()
        session.end_activity.assert_awaited_once()
        session.close.assert_not_called()
        factory.assert_awaited_once()
        with pytest.raises(DesktopError) as closed:
            await runtime.execute(first, ListDesktopWindows())
        assert closed.value.code == "input_stopped"
        await second.activity.close()
        assert session.end_activity.await_count == 2
    finally:
        await runtime.close()


@pytest.mark.anyio
@pytest.mark.parametrize("code", ["input_busy", "desktop_busy", "focus_changed", "target_obscured"])
async def test_preflight_conflicts_are_not_user_takeover_and_do_not_replay_input(code: str) -> None:
    session = native()
    session.input.side_effect = DesktopError(code, "Input blocked before submission")
    factory = AsyncMock(return_value=session)
    runtime = DesktopRuntime(factory)
    current = scope()
    command = DesktopInput("window", "observation", DesktopMove(DesktopPoint(20, 40), 120))
    try:
        with pytest.raises(DesktopError) as failure:
            await runtime.execute(current, command)
        assert failure.value.code == code
        await runtime.execute(current, ListDesktopWindows())
        session.list_windows.assert_awaited_once()
        session.input.assert_awaited_once_with(command)
        session.end_activity.assert_not_called()
        factory.assert_awaited_once()
    finally:
        await runtime.close()


@pytest.mark.anyio
@pytest.mark.parametrize("code", ["user_interrupted", "input_stopped", "input_interrupted", None])
async def test_activity_stop_survives_reset_and_queued_actions_but_not_a_new_turn(code: str | None) -> None:
    first, second = native(), native()
    first.end_activity.return_value = True
    factory = AsyncMock(side_effect=[first, second])
    runtime = DesktopRuntime(factory)
    current = scope()
    try:
        if code is None:
            # 空闲期间按 Esc，直到收束时才收到停止回执。
            await runtime.execute(current, ListDesktopWindows())
        else:
            command = DesktopInput("window", "observation", DesktopMove(DesktopPoint(20, 40), 120))
            first.input.side_effect = DesktopError(code, "Activity stopped")
            results = await asyncio.gather(
                runtime.execute(current, command), runtime.execute(current, ListDesktopWindows()),
                return_exceptions=True,
            )
            assert [error.code for error in results if isinstance(error, DesktopError)] == [code, "input_stopped"]
            first.input.assert_awaited_once_with(command)
            first.list_windows.assert_not_called()
        await runtime.reset_session(current.session_id, current.activity)
        with pytest.raises(DesktopError) as stopped:
            await runtime.execute(current, ListDesktopWindows())
        assert stopped.value.code == "input_stopped"
        factory.assert_awaited_once()
        await current.activity.close()
        await runtime.execute(scope(), ListDesktopWindows())
        second.list_windows.assert_awaited_once()
    finally:
        await runtime.close()


@pytest.mark.anyio
async def test_activity_cleanup_does_not_wait_for_other_sessions_or_run_twice() -> None:
    entered, release, ending = asyncio.Event(), asyncio.Event(), asyncio.Event()
    root, child = native(), native()

    async def hold_operation() -> DesktopWindows:
        entered.set()
        await release.wait()
        return DesktopWindows((), False)

    async def hold_end() -> bool:
        ending.set()
        await release.wait()
        return False

    root.end_activity.side_effect = hold_end
    child.list_windows.side_effect = hold_operation
    runtime = DesktopRuntime(AsyncMock(side_effect=[root, child]))
    current = scope()
    await runtime.execute(current, ListDesktopWindows())
    running = asyncio.create_task(runtime.execute(scope("child"), ListDesktopWindows()))
    await entered.wait()
    first = asyncio.create_task(current.activity.close())
    second = asyncio.create_task(current.activity.close())
    try:
        await asyncio.wait_for(ending.wait(), 2)
        assert not first.done() and not second.done()
        root.end_activity.assert_awaited_once()
    finally:
        release.set()
        await asyncio.gather(first, second, running)
        await runtime.close()


@pytest.mark.anyio
async def test_activity_cleanup_failure_discards_process() -> None:
    session = native()
    session.end_activity.side_effect = DesktopError("timeout", "Cleanup timed out")
    runtime = DesktopRuntime(AsyncMock(return_value=session))
    current = scope()
    await runtime.execute(current, ListDesktopWindows())
    with pytest.raises(DesktopError, match="Cleanup timed out"):
        await current.activity.close()
    session.close.assert_awaited_once()
    assert not runtime._entries
    await runtime.close()


@pytest.mark.anyio
async def test_cross_session_fifo_and_cancelled_queue_does_not_start() -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    first, second = native(), native()

    async def blocked() -> DesktopWindows:
        entered.set()
        await release.wait()
        return DesktopWindows((), False)

    first.list_windows.side_effect = blocked
    factory = AsyncMock(side_effect=[first, second])
    runtime = DesktopRuntime(factory)
    running = asyncio.create_task(runtime.execute(scope(), ListDesktopWindows()))
    await entered.wait()
    cancelled = asyncio.create_task(runtime.execute(scope("cancelled"), ListDesktopWindows()))
    queued = asyncio.create_task(runtime.execute(scope("child"), ListDesktopWindows()))
    await asyncio.sleep(0)
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert factory.await_count == 1
    release.set()
    await asyncio.gather(running, queued)
    assert factory.await_count == 2
    await runtime.close()
    assert not runtime._entries


@pytest.mark.anyio
async def test_close_cancels_active_and_rejects_old_queued_requests() -> None:
    entered = asyncio.Event()
    session = native()

    async def blocked() -> DesktopWindows:
        entered.set()
        await asyncio.Future()
        return DesktopWindows((), False)

    session.list_windows.side_effect = blocked
    factory = AsyncMock(return_value=session)
    runtime = DesktopRuntime(factory)
    running = asyncio.create_task(runtime.execute(scope(), ListDesktopWindows()))
    await entered.wait()
    queued = asyncio.create_task(runtime.execute(scope(), ListDesktopWindows()))
    await asyncio.sleep(0)
    await asyncio.wait_for(asyncio.gather(runtime.close_session("root"), runtime.close_session("root")), 2)
    with pytest.raises(asyncio.CancelledError):
        await running
    with pytest.raises(DesktopError, match="closed while queued"):
        await queued
    session.close.assert_awaited_once()
    await runtime.close()
    with pytest.raises(DesktopError, match="runtime is closed"):
        await runtime.execute(scope(), ListDesktopWindows())
    assert factory.await_count == 1


@pytest.mark.anyio
async def test_cancelled_close_waiter_does_not_abandon_resources() -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    session = native()

    async def close() -> None:
        entered.set()
        await release.wait()

    session.close.side_effect = close
    runtime = DesktopRuntime(AsyncMock(return_value=session))
    await runtime.execute(scope(), ListDesktopWindows())
    closing = asyncio.create_task(runtime.close())
    await entered.wait()
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    release.set()
    await asyncio.wait_for(runtime.close(), 2)
    assert not runtime._entries
    session.close.assert_awaited_once()


@pytest.mark.anyio
async def test_close_failure_retains_ownership_and_retries() -> None:
    session = native()
    session.close.side_effect = [OSError("close failed"), None]
    runtime = DesktopRuntime(AsyncMock(return_value=session))
    await runtime.execute(scope(), ListDesktopWindows())
    with pytest.raises(ExceptionGroup):
        await runtime.close()
    assert "root" in runtime._entries
    await runtime.close()
    assert not runtime._entries


@pytest.mark.anyio
@pytest.mark.parametrize("code", ["stale_observation", "protocol_error"])
async def test_failed_requests_are_not_replayed(code: str) -> None:
    session = native()
    session.list_windows.side_effect = DesktopError(code, "failed")
    factory = AsyncMock(return_value=session)
    runtime = DesktopRuntime(factory)
    with pytest.raises(DesktopError):
        await runtime.execute(scope(), ListDesktopWindows())
    assert session.list_windows.await_count == 1 and factory.await_count == 1
    assert session.close.await_count == (code == "protocol_error")
    await runtime.close()
