# -*- coding: utf-8 -*-

import asyncio
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock,
)

import pytest
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput

from agent.application.turns.context_usage import ContextUsageProjection
from agent.domain.policies import preset_permissions
from agent.ports.environment import (
    EnvironmentSwitchError,
    SignInPrompt,
    SignInRequired,
)
from frontends.interaction import PromptContext
from frontends.tui.adapters.keyboard import install_enhanced_vt_parser
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.features.environment import (
    choose_environment,
    sign_in,
)
from frontends.tui.features.processes import stop_all_exec_sessions
from frontends.tui.session.dispatch import (
    DispatchAction,
    TuiCommandDispatcher,
)
from frontends.tui.session.state import (
    TuiSessionState,
    preload_tui_prompt_context,
)

SERVER = "https://intranet.example:8443"
LINK = f"{SERVER}/login?request=temporary"


def _dispatcher(remote=False):
    runtime = TuiRuntime()
    environment = SimpleNamespace(
        remote=remote, server_url=SERVER if remote else None,
        connect=AsyncMock(), sign_out=AsyncMock(), switch_local=AsyncMock(),
    )
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=runtime, application=Mock()),
        environment=environment,
        settings=SimpleNamespace(
            permissions=preset_permissions("auto"),
            fresh_preferences=AsyncMock(return_value={"primary": {"model": "test-model"}}),
            config=SimpleNamespace(load=Mock(return_value={})),
        ),
        history_workspace=".",
        skill_catalog=AsyncMock(return_value=()),
        file_search=Mock(),
        attach=Mock(),
        conversation=SimpleNamespace(context_usage=ContextUsageProjection(), reset=AsyncMock()),
    )
    state = TuiSessionState(
        remote=remote, permissions=host.settings.permissions, workspace_label=".",
        pref_config={} if remote else {"primary": {"model": "test-model"}}, model="test-model",
    )
    state.apply_prompt_context(runtime)
    return TuiCommandDispatcher(host, runtime, state, Mock(), protocol_client=Mock())


async def _menu(runtime, view_id, body_text=""):
    menu = runtime.screen.menu
    async with asyncio.timeout(2):
        while True:
            state = menu.state
            if state and state.request.view_id == view_id and body_text in " ".join(state.request.body):
                return state.request
            await asyncio.sleep(0)


def _press(runtime, key, data=""):
    event = SimpleNamespace(key_sequence=(SimpleNamespace(key=key),), data=data)
    assert runtime.screen.menu.handle_key_event(event)


@pytest.mark.anyio
@pytest.mark.parametrize(("method", "code"), [("browser", ""), ("device", "TEST-CODE")])
async def test_first_sign_in_uses_transient_menu_and_resets_only_after_success(method, code):
    dispatcher = _dispatcher()
    runtime, host = dispatcher.runtime, dispatcher.host
    runtime.replace_transcript = Mock()
    runtime.input_model.history.append_string("local draft")
    dispatcher.state.replace_pending_prompt_extras({"private": "local"})
    complete = asyncio.Event()

    async def connect(selected_method, show, *, restore):
        assert not restore
        if selected_method is None:
            return SignInRequired(SERVER)
        assert selected_method == method
        show(SignInPrompt(LINK, code))
        await complete.wait()
        host.environment.remote = True
        host.environment.server_url = SERVER

    host.environment.connect.side_effect = connect
    task = asyncio.create_task(dispatcher.dispatch("/env"))
    try:
        root = await _menu(runtime, "env")
        assert [(item.label, item.is_current) for item in root.options] == [("Local", True), ("Cloud", False)]
        _press(runtime, Keys.Down)
        _press(runtime, Keys.ControlM)
        methods = await _menu(runtime, "env:cloud", SERVER)
        assert [item.label for item in methods.options[:2]] == ["Sign in with browser", "Sign in with device code"]
        if code:
            _press(runtime, Keys.Down)
        _press(runtime, Keys.ControlM)
        await _menu(runtime, "env:waiting", LINK)
        visible = "".join(text for _, text in runtime.screen.menu.fragments())
        assert code in visible
        assert LINK in visible
        assert not runtime.context.remote
        runtime.replace_transcript.assert_not_called()
        host.attach.clear_pending_attachments.assert_not_called()
        complete.set()
        assert await asyncio.wait_for(task, 2) is DispatchAction.HANDLED
        assert not runtime.screen.menu.active
        assert runtime.context == PromptContext(model="", remote=True)
        runtime.replace_transcript.assert_called_once_with(())
        host.attach.clear_pending_attachments.assert_called_once_with()
        assert not dispatcher.state.consume_pending_prompt_extras()
        assert not runtime.input_model.history.entries()
        assert not dispatcher.state.pref_config
        assert LINK not in repr(host.frontend.application.emit.call_args_list)
        assert "TEST-CODE" not in repr(host.frontend.application.emit.call_args_list)
        host.conversation.reset.assert_not_awaited()
        host.settings.fresh_preferences.assert_not_awaited()
        host.skill_catalog.assert_not_awaited()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


@pytest.mark.anyio
@pytest.mark.parametrize("method", [None, "browser", "device"])
async def test_startup_login_uses_preferences_and_can_be_cancelled(method):
    with create_pipe_input() as terminal:
        install_enhanced_vt_parser(terminal)
        runtime = TuiRuntime(input_obj=terminal, output_obj=DummyOutput())
        runtime.begin_startup_gate()
        environment = SimpleNamespace(connect=AsyncMock(side_effect=[SignInRequired(SERVER), None]))
        await runtime.open()
        preferences = "http://127.0.0.1:37300/preferences"
        task = asyncio.create_task(sign_in(runtime, environment, restore=True, preferences_url=preferences))
        try:
            menu = await _menu(runtime, "env:cloud", SERVER)
            assert preferences in " ".join(menu.body)
            assert [item.value for item in menu.options] == ["browser", "device", "quit"]
            if method is None:
                terminal.send_text("\x1b")
                assert not await asyncio.wait_for(task, 2)
                environment.connect.assert_awaited_once()
            else:
                terminal.send_text("\x1b[B\r" if method == "device" else "\r")
                assert await asyncio.wait_for(task, 2)
                assert environment.connect.await_args.args[0] == method
            assert all(call.kwargs["restore"] for call in environment.connect.await_args_list)
            assert runtime.startup_gate_active and not runtime.screen.menu.active
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await runtime.close()


@pytest.mark.anyio
async def test_startup_escape_cancels_each_wait_and_returns_to_methods():
    cancelled = []

    async def connect(method, show, *, restore):
        assert restore
        if method is None:
            return SignInRequired(SERVER)
        show(SignInPrompt(LINK, "TEST-CODE" if method == "device" else ""))
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(method)

    with create_pipe_input() as terminal:
        install_enhanced_vt_parser(terminal)
        runtime = TuiRuntime(input_obj=terminal, output_obj=DummyOutput())
        runtime.begin_startup_gate()
        await runtime.open()
        environment = SimpleNamespace(connect=AsyncMock(side_effect=connect))
        task = asyncio.create_task(sign_in(runtime, environment, restore=True))
        try:
            await _menu(runtime, "env:cloud", SERVER)
            for index, keys in enumerate(("\r", "\x1b[B\r")):
                terminal.send_text(keys)
                await _menu(runtime, "env:waiting", LINK)
                terminal.send_text("\x1b")
                choices = await _menu(runtime, "env:cloud", SERVER)
                assert choices.selected == index
                assert LINK not in str(choices.body)
                assert runtime.startup_gate_active
            assert cancelled == ["browser", "device"]
            assert environment.connect.await_count == 3
            terminal.send_text("\x1b")
            assert not await asyncio.wait_for(task, 2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await runtime.close()


@pytest.mark.anyio
@pytest.mark.parametrize("starting", [False, True])
async def test_escape_cancels_pending_login_and_preserves_local_draft(starting):
    dispatcher = _dispatcher()
    runtime, host = dispatcher.runtime, dispatcher.host
    host.environment.server_url = SERVER
    runtime.replace_transcript = Mock()
    dispatcher.state.replace_pending_prompt_extras({"draft": "keep"})
    cancelled = asyncio.Event()
    authorized = asyncio.Event()

    async def connect(method, show, *, restore):
        assert not restore
        if method is None:
            return SignInRequired(SERVER)
        show(SignInPrompt(LINK))
        try:
            await authorized.wait()
            show(None)
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    host.environment.connect.side_effect = connect
    task = asyncio.create_task(dispatcher.dispatch("/env"))
    try:
        await _menu(runtime, "env")
        runtime.screen.menu.finish("cloud")
        await _menu(runtime, "env:cloud")
        runtime.screen.menu.finish("browser")
        await _menu(runtime, "env:waiting", LINK)
        sign_in = runtime.screen.menu.state
        if starting:
            authorized.set()
            waiting = await _menu(runtime, "env:waiting", "Retrying automatically")
            assert waiting.title == "Starting cloud environment…"
            assert LINK not in str(waiting.body)
            assert runtime.screen.menu.state is sign_in
        _press(runtime, Keys.Escape)
        assert await asyncio.wait_for(task, 2) is DispatchAction.HANDLED
        assert cancelled.is_set()
        assert dispatcher.state.consume_pending_prompt_extras() == {"draft": "keep"}
        host.attach.clear_pending_attachments.assert_not_called()
        runtime.replace_transcript.assert_not_called()
        assert not runtime.context.remote
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


@pytest.mark.anyio
@pytest.mark.parametrize("action", ["reconnect", "sign-out", "local"])
async def test_active_cloud_allows_reconnect_or_return_to_local(action):
    dispatcher = _dispatcher(remote=True)
    runtime, host = dispatcher.runtime, dispatcher.host
    runtime.replace_transcript = Mock()

    async def local():
        host.environment.remote = False

    host.environment.switch_local.side_effect = local
    host.environment.sign_out.side_effect = local
    host.environment.connect.return_value = None
    task = asyncio.create_task(dispatcher.dispatch("/env"))
    try:
        root = await _menu(runtime, "env")
        assert root.selected == 1 and root.options[1].is_current
        if action == "local":
            runtime.screen.menu.finish("local")
        else:
            runtime.screen.menu.finish("cloud")
            management = await _menu(runtime, "env:cloud", SERVER)
            assert [item.label for item in management.options] == ["Reconnect", "Sign out"]
            runtime.screen.menu.finish("connect" if action == "reconnect" else "sign-out")
        assert await asyncio.wait_for(task, 2) is DispatchAction.HANDLED
        if action == "reconnect":
            assert runtime.context.remote
            runtime.replace_transcript.assert_not_called()
            host.attach.clear_pending_attachments.assert_not_called()
            host.environment.connect.assert_awaited_once()
        else:
            assert not runtime.context.remote
            assert "test-model" in runtime.context.model
            runtime.replace_transcript.assert_called_once_with(())
            host.skill_catalog.assert_awaited_once()
            assert host.environment.sign_out.await_count == int(action == "sign-out")
            assert host.environment.switch_local.await_count == int(action == "local")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


@pytest.mark.anyio
async def test_failed_probe_offers_retry_without_changing_environment():
    runtime = TuiRuntime()
    environment = SimpleNamespace(
        remote=False, server_url=SERVER,
        connect=AsyncMock(side_effect=[EnvironmentSwitchError("Cannot reach the server."), SignInRequired(SERVER)]),
    )
    task = asyncio.create_task(choose_environment(runtime, environment))
    try:
        await _menu(runtime, "env")
        runtime.screen.menu.finish("cloud")
        menu = await _menu(runtime, "env:cloud", "/preferences")
        assert "Cannot reach the server." in menu.status
        assert [item.value for item in menu.options] == ["retry"]
        _press(runtime, Keys.ControlM)
        await _menu(runtime, "env:cloud", SERVER)
        assert environment.connect.await_count == 2
        _press(runtime, Keys.Escape)
        assert not await asyncio.wait_for(task, 2)
        assert not environment.remote
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await runtime.close()


@pytest.mark.anyio
async def test_cloud_skips_local_settings_and_blocks_local_actions_including_during_turns():
    dispatcher = _dispatcher(remote=True)
    host, runtime = dispatcher.host, dispatcher.runtime
    await preload_tui_prompt_context(host)
    await dispatcher.state.refresh_for_prompt(host)
    assert "Cloud" in "".join(text for _, text in runtime.screen._footer_fragments())
    host.settings.config.load.assert_not_called()
    host.settings.fresh_preferences.assert_not_awaited()
    commands = {item.display_text for item in runtime.input_model.completer.slash_completions(Document("/"))}
    assert {"/env", "/resume", "/ps"} <= commands
    assert not commands.intersection({"/model", "/diff", "/review", "/permissions", "/mcp", "/skills"})
    assert await dispatcher.dispatch("/review") is DispatchAction.HANDLED
    assert dispatcher.handle_stream_command("/provider", Mock())
    assert not dispatcher.handle_stream_command("/env", Mock())
    runtime.select_menu = AsyncMock()
    runtime.set_execution_active(True)
    assert await dispatcher.dispatch("/env") is DispatchAction.HANDLED
    runtime.select_menu.assert_not_awaited()
    runtime.set_execution_active(False)
    host.terminals = SimpleNamespace(stop_all=AsyncMock(return_value=()))
    await stop_all_exec_sessions(runtime, host)
    host.terminals.stop_all.assert_awaited_once()
    await runtime.close()
