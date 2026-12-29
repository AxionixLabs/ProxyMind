# -*- coding: utf-8 -*-

"""验证 TUI 命令注册、分派和会话副作用。

这些场景共同约束单一命令表，维持整体可防止注册与执行契约分散。
"""

import asyncio
import typing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    Mock
)
from tests.fixtures import public_identifiers as published

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from infrastructure.errors import AppError
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore
from frontends.terminal.capabilities import DEGRADED_TERMINAL_CAPABILITIES
from agent.application.config.skills import SkillSpec
from metadata import const
from agent.domain.transcripts import TranscriptEntry
from agent.domain.policies import preset_permissions
from agent.harness.process_lifecycle import ProcessLifecycle
from agent.ports.conversation import LocalSessionsPort
from agent.ports.session_deletion import SessionDeletionResult
from agent.protocol import AssistantReplySnapshot
from frontends.tui.contracts.resume import (
    ResumeRow,
    ResumeSessionStatus,
)
from frontends.tui.core.models import (
    MenuDescriptionLayout,
    STANDARD_MENU_FOOTER_HINT,
    TranscriptBacktrackRequest,
)
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.core.styles import BODY_STYLE, BRIGHT_STYLE, prompt_style
from frontends.tui.features import tool_service
from protocol.transport import config as transport_config
from frontends.tui.features.model import (
    choose_provider,
    save_active_provider,
)
from frontends.tui.features.context import save_primary_pref_field
from frontends.tui.features.transcript_export import TranscriptExporter
from frontends.tui.features.skills import choose_skill
from frontends.tui.features.conversation import ForkLiveStatus
from frontends.tui.features.conversation import confirm_archive_session
from frontends.tui.features.conversation import confirm_delete_session
from frontends.tui.prompting.commands import (
    SlashCommandCompleter,
    canonical_command_label,
    command_names,
    command_spec,
    is_unrecognized_slash_command,
    parameterized_command_texts,
    resolve_slash_command,
    stream_command_label,
    stream_command_policy,
    submission_uses_transient_surface,
)
from frontends.tui.session.dispatch import (
    DispatchAction,
    TuiCommandDispatcher as _TuiCommandDispatcher,
)


def TuiCommandDispatcher(*args, **kwargs) -> _TuiCommandDispatcher:
    """构造显式绑定协议命令端口的 TUI 命令分派器。"""
    kwargs["protocol_client"] = Mock(spec=LocalSessionsPort)
    return _TuiCommandDispatcher(*args, **kwargs)


def _conversation(
    *,
    cid: str | None = None,
    sid: str | None = None,
    reset: AsyncMock | None = None,
    archive_current: AsyncMock | None = None,
    delete_current: AsyncMock | None = None,
    recent: Mock | None = None,
    read_transcript: Mock | None = None,
    resume: AsyncMock | None = None,
) -> SimpleNamespace:
    """构造 TUI 命令测试使用的根会话边界。"""
    return SimpleNamespace(
        cid=cid,
        sid=sid,
        reset=reset if reset is not None else AsyncMock(),
        archive_current=(
            archive_current
            if archive_current is not None
            else AsyncMock()
        ),
        delete_session=(
            delete_current
            if delete_current is not None
            else AsyncMock()
        ),
        archive=AsyncMock(),
        resume=resume if resume is not None else AsyncMock(),
        history=SimpleNamespace(
            recent=recent if recent is not None else Mock(return_value=[]),
            read_transcript=(
                read_transcript
                if read_transcript is not None
                else Mock(return_value=())
            ),
            unarchive=Mock(return_value={"status": "active"}),
        ),
    )


def test_root_command_completion_order_is_stable() -> None:
    completions = _completions("/")

    assert [item.display_text for item in completions] == [
        "/new",
        "/resume",
        "/archive",
        "/delete",
        "/fork",
        "/permissions",
        "/model",
        "/provider",
        "/effort",
        "/preferences",
        "/compact",
        "/tools",
        "/hooks",
        "/review",
        "/agent",
        "/listen",
        "/mailbox",
        "/web",
        "/diff",
        "/export",
        "/raw",
        "/copy",
        "/goal",
        "/queue",
        "/timeline",
        "/ps",
        "/stop",
        "/mcp",
        published.LINK,
        published.MODE,
        published.UNLINK,
        published.HOME,
        published.STOP,
        "/skills",
        "/shutdown",
        "/quit",
    ]
    assert next(
        item for item in completions
        if item.display_text == "/skills"
    ).text == "/skills"


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        ("/q", "/quit"),
        ("/exit", "/quit"),
        ("quit", "/quit"),
        ("/MCP STATUS", "/mcp status"),
        ("/model gpt-test", "/model"),
    ),
)
def test_command_labels_use_canonical_names(value: str, expected: str) -> None:
    assert canonical_command_label(value) == expected


@pytest.mark.anyio
async def test_skills_command_opens_native_skill_input(
    tmp_path: Path,
) -> None:
    runtime = TuiRuntime()
    skill = SkillSpec(
        name="review",
        description=(
            "Review the current changes and report every important issue "
            "without omitting details"
        ),
        source="project",
        root=Path("skills/review"),
        entry=Path("skills/review/SKILL.md"),
    )
    runtime.input_model.set_skills((skill,))
    runtime.select_menu = AsyncMock(return_value="list")
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))

    selected = await choose_skill(runtime, session, (skill,))

    assert selected is None
    assert runtime.screen.input.buffer.text == "@"
    assert runtime.screen.input.buffer.cursor_position == 1
    root_request = runtime.select_menu.await_args.args[0]
    assert root_request.title == "Skills"
    assert root_request.options[0].label == "List skills"
    assert root_request.view_id == "skills:root"
    assert root_request.status == "Browse and manage available skills."
    assert root_request.help_text == ""
    assert root_request.footer_hint == STANDARD_MENU_FOOTER_HINT


@pytest.mark.anyio
async def test_cancelled_skills_menu_keeps_input_empty(tmp_path: Path) -> None:
    runtime = TuiRuntime()
    runtime.select_menu = AsyncMock(return_value=None)
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))

    assert await choose_skill(runtime, session, ()) is None
    assert runtime.screen.input.buffer.text == ""


@pytest.mark.anyio
async def test_provider_selection_persists_active_profile(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    store.ensure()
    store.update({
        ("model_providers", "claude-main", "name"): "Claude",
        ("model_providers", "claude-main", "kind"): "anthropic",
        ("model_providers", "claude-main", "model"): "claude-test",
        ("model_providers", "claude-main", "route"): "messages",
        ("model_providers", "claude-main", "reasoning_effort"): "high",
        ("model_providers", "claude-main", "api_key"): "",
        ("model_providers", "claude-main", "base_url"): "",
    })
    session = ConfigSession(store)
    runtime = TuiRuntime()
    runtime.select_menu = AsyncMock(return_value="claude-main")

    selected = await choose_provider(runtime, session)
    saved = await save_active_provider(session, selected or "")

    assert store.read_raw()["model_provider"] == "claude-main"
    assert saved["primary"]["name"] == "Claude"
    assert saved["primary"]["kind"] == "anthropic"
    request = runtime.select_menu.await_args.args[0]
    assert [option.value for option in request.options] == [
        "openai-main",
        "claude-main",
    ]
    assert request.options[-1].detail == "anthropic · claude-test · messages"
    assert request.view_id == "model:provider"
    assert request.title == "Update Model Provider"
    assert request.title_accent_suffix == ""
    assert request.status == "Choose the provider used by the primary model."
    assert request.help_text == ""
    assert request.footer_hint == STANDARD_MENU_FOOTER_HINT
    assert (
        request.description_layout
        is MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW
    )
    assert [option.is_current for option in request.options] == [
        True,
        False,
    ]
    assert request.selected == 0


@pytest.mark.anyio
async def test_model_commands_update_the_active_provider_profile(tmp_path) -> None:
    store = ConfigStore(tmp_path / "config.toml")
    session = ConfigSession(store)

    model_pref = await save_primary_pref_field(session, "model", "gpt-test")
    effort_pref = await save_primary_pref_field(
        session,
        "reasoning_effort",
        "high",
    )

    profile = store.read_raw()["model_providers"]["openai-main"]
    assert profile["model"] == "gpt-test"
    assert profile["reasoning_effort"] == "high"
    assert model_pref["primary"]["enabled"] is True
    assert effort_pref["primary"]["reasoning_effort"] == "high"


@pytest.mark.anyio
async def test_model_command_reports_model_and_effort(monkeypatch) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    views = []
    runtime = TuiRuntime()
    state = SimpleNamespace(
        pref_config={"primary": {"model": "old-model"}},
        merge_primary=Mock(),
        apply_prompt_context=Mock(),
    )
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
    )
    monkeypatch.setattr(
        dispatch_module,
        "persist_primary_pref",
        AsyncMock(return_value={
            "model": "gpt-5.6-sol",
            "reasoning_effort": "medium",
        }),
    )

    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        state,
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/model gpt-5.6-sol")

    assert action is DispatchAction.HANDLED
    result = next(
        view for view in views
        if view.type == "tui.output" and view.renderable is not None
    )
    assert "".join(text for _style, text in result.renderable.fragments) == (
        "• Model changed to gpt-5.6-sol medium"
    )


@pytest.mark.anyio
async def test_shutdown_command_reports_stopping_runtime_status() -> None:
    views = []
    lifecycle = ProcessLifecycle()
    request_termination = Mock()
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        service_runtime=SimpleNamespace(
            request_termination_on_close=request_termination,
        ),
        lifecycle=lifecycle,
    )
    dispatcher = TuiCommandDispatcher(
        host,
        TuiRuntime(),
        SimpleNamespace(),
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/shutdown")

    assert action is DispatchAction.EXIT
    request_termination.assert_called_once_with()
    assert lifecycle.stop_event.is_set()
    result = next(
        view for view in views
        if view.type == "tui.output" and view.renderable is not None
    )
    assert "".join(text for _style, text in result.renderable.fragments) == (
        "• Stopping backend runtime."
    )
    assert result.renderable.fragments[0][0] == prompt_style(BODY_STYLE)
    assert result.renderable.fragments[1][0] == prompt_style(BRIGHT_STYLE)


@pytest.mark.anyio
async def test_preferences_uses_browser_status_without_command_prefix(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    views = []
    open_url = AsyncMock()
    monkeypatch.setattr(dispatch_module.FileAssist, "open_url", open_url)
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
        configuration_service_url=lambda: "http://127.0.0.1:8765",
    )

    action = await dispatcher.dispatch("/preferences")

    assert action is DispatchAction.HANDLED
    open_url.assert_awaited_once_with("http://127.0.0.1:8765/pref")
    result = next(view for view in views if view.renderable is not None)
    text = "".join(text for _style, text in result.renderable.fragments)
    assert text == (
        "• Opened http://127.0.0.1:8765/pref in your browser."
    )
    assert not text.startswith("/preferences")


@pytest.mark.anyio
async def test_preferences_browser_failure_uses_failure_status(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    views = []
    monkeypatch.setattr(
        dispatch_module.FileAssist,
        "open_url",
        AsyncMock(side_effect=OSError("browser unavailable")),
    )
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
        configuration_service_url=lambda: "http://127.0.0.1:8765",
    )

    action = await dispatcher.dispatch("/preferences")

    assert action is DispatchAction.HANDLED
    result = next(view for view in views if view.renderable is not None)
    text = "".join(text for _style, text in result.renderable.fragments)
    assert text == (
        "■ Failed to open browser for http://127.0.0.1:8765/pref: "
        "browser unavailable"
    )
    assert not text.startswith("/preferences")


def test_tool_service_prefix_keeps_command_order() -> None:
    completions = _completions("/h")

    assert [item.display_text for item in completions] == [
        "/hooks",
        published.LINK,
        published.MODE,
        published.UNLINK,
        published.HOME,
        published.STOP,
    ]


def test_provider_completion_opens_bare_secondary_menu() -> None:
    completion = _completions("/pro")[0]

    assert completion.display_text == "/provider"
    assert completion.text == "/provider"


def test_complete_command_remains_available_to_the_menu() -> None:
    assert [item.display_text for item in _completions("/mc")] == ["/mcp"]
    assert [item.display_text for item in _completions("/mcp")] == ["/mcp"]
    assert [
        item.display_text for item in _slash_completions("/mcp")
    ] == ["/mcp"]


def test_command_matching_prioritizes_exact_alias() -> None:
    assert [
        item.display_text for item in _slash_completions("/q")
    ] == ["/q", "/queue", "/quit"]


@pytest.mark.anyio
async def test_thread_task_commands_are_local_except_explicit_budgeted_execution():
    views = []
    tasks = SimpleNamespace(
        goal=AsyncMock(return_value=None), queued=AsyncMock(return_value=("waiting",)),
        timeline=AsyncMock(return_value=()),
    )
    host = SimpleNamespace(
        frontend=SimpleNamespace(application=SimpleNamespace(emit=views.append)),
        conversation=_conversation(cid="cid", sid="sid"), thread_tasks=tasks,
    )
    dispatcher = TuiCommandDispatcher(host, TuiRuntime(), SimpleNamespace(), SimpleNamespace())
    for command in ("/goal", "/queue", "/timeline", "/goal pause", "/goal clear", "/goal run 0 invalid"):
        assert await dispatcher.dispatch(command) is DispatchAction.HANDLED
    assert [call.args for call in tasks.goal.await_args_list] == [
        ("cid", "sid", action) for action in ("get", "pause", "clear")
    ]
    tasks.queued.assert_awaited_once_with("cid", "sid")
    tasks.timeline.assert_awaited_once_with("cid", "sid", 25)
    assert await dispatcher.dispatch("/goal run 1234 Preserve Case") is DispatchAction.GOAL_TURN
    goal = dispatcher.take_goal()
    assert goal.objective == "Preserve Case" and goal.budget == 1234
    with pytest.raises(RuntimeError):
        dispatcher.take_goal()


def test_command_matching_distinguishes_empty_and_argument_states() -> None:
    assert _slash_completions("/aaa") == ()
    assert _slash_completions("/model ") is None


@pytest.mark.parametrize(
    "value",
    [
        "/permissions",
        "/provider",
        "/effort",
        "/resume",
        "/hooks",
        "/review",
        "/agent",
        "/listen",
        "/mailbox",
        "/ps",
        "/mcp",
        published.LINK,
        published.MODE,
    ],
)
def test_bare_surface_commands_stage_their_submission(value) -> None:
    assert submission_uses_transient_surface(value)


@pytest.mark.parametrize("value", ["hello", "/mcp status", "/model gpt-test", "/q"])
def test_non_surface_inputs_commit_directly(value) -> None:
    assert not submission_uses_transient_surface(value)


def test_command_catalog_preserves_dispatch_and_input_policies() -> None:
    assert command_names("quit") == frozenset({"/quit", "/q", "/exit", "quit", "exit"})
    assert parameterized_command_texts() == ("/model ",)
    assert stream_command_policy("hello") is None
    assert stream_command_policy("$review") is None
    assert stream_command_policy("/review") == "reject"
    assert stream_command_policy("/review focus on auth") == "reject"
    assert stream_command_label("/mcp restart now") == "/mcp restart"


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        ("/permissions", "settings_settlement"),
        ("/model gpt-test", "settings_settlement"),
        ("/provider", "settings_settlement"),
        ("/effort", "settings_settlement"),
        (published.MODE, "settings_settlement"),
        ("/preferences", "local_snapshot"),
        ("/tools", "local_snapshot"),
        ("/diff", "local_snapshot"),
        ("/copy", "interactive_panel"),
        ("/ps", "local_snapshot"),
        ("/listen status", "local_snapshot"),
        ("/mcp status", "local_snapshot"),
        ("/hooks", "interactive_panel"),
        ("/agent", "interactive_panel"),
        ("/listen", "interactive_panel"),
        ("/mailbox", "interactive_panel"),
        ("/mcp", "reject"),
        ("/skills", "interactive_panel"),
        ("/listen start", "background_barrier"),
        ("/listen stop", "background_barrier"),
        ("/mcp start", "background_barrier"),
        ("/mcp force", "background_barrier"),
        ("/stop", "background_action"),
        (published.LINK, "background_barrier"),
        (published.HOME, "background_barrier"),
        ("/quit", "interrupt"),
        ("/shutdown", "interrupt"),
        ("/new", "reject"),
        ("/resume", "reject"),
        ("/archive", "reject"),
        ("/delete", "reject"),
        ("/fork", "reject"),
        ("/compact", "reject"),
        ("/review", "reject"),
        ("/review focus on auth", "reject"),
        ("/mcp stop", "reject"),
        ("/mcp restart", "reject"),
        (published.UNLINK, "reject"),
        (published.STOP, "reject"),
        ("! rg foo", "reject"),
    ),
)
def test_command_catalog_declares_complete_stream_capabilities(
    value: str,
    expected: str,
) -> None:
    assert stream_command_policy(value) == expected


def test_command_specs_expose_task_availability() -> None:
    assert command_spec("permissions").available_during_task
    assert command_spec("mcp").available_during_task
    assert not command_spec("resume").available_during_task
    assert not command_spec("review").available_during_task
    assert command_spec("permissions").requires_stream_action
    assert command_spec("mcp").requires_stream_action
    assert not command_spec("quit").requires_stream_action
    assert not command_spec("resume").requires_stream_action
    assert command_spec("review").completion_meta == (
        "review my current changes and find issues"
    )
    assert command_spec("review").accepts_arguments


def test_new_command_accepts_an_optional_session_name() -> None:
    assert resolve_slash_command("/new review-auth") is not None


@pytest.mark.parametrize(
    "value",
    [
        "/permissions",
        "/MODEL gpt-test",
        "/provider",
        "/mcp start",
        "/listen start",
        "/listen stop",
        "/listen status",
        "/mailbox",
        "/review",
        "/review focus on auth",
        "/q",
    ],
)
def test_registered_slash_command_inputs_are_resolved(value) -> None:
    assert resolve_slash_command(value) is not None
    assert not is_unrecognized_slash_command(value)


@pytest.mark.parametrize(
    "value",
    [
        "/今天天气",
        "/compact later",
        "/provider openai-main",
        "/mcp unknown",
        "/listen restart",
        f"{published.MODE} app",
    ],
)
def test_unknown_or_invalid_slash_command_inputs_are_rejected(value) -> None:
    assert resolve_slash_command(value) is None
    assert is_unrecognized_slash_command(value)


def test_root_slash_only_opens_completion() -> None:
    assert resolve_slash_command("/") is None
    assert not is_unrecognized_slash_command("/")


@pytest.mark.anyio
async def test_provider_menu_reports_config_load_failure(monkeypatch) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        settings=SimpleNamespace(config=SimpleNamespace()),
    )
    monkeypatch.setattr(
        dispatch_module,
        "choose_provider",
        AsyncMock(side_effect=ValueError("config is invalid")),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/provider")

    assert action is DispatchAction.HANDLED
    assert "Failed: config is invalid" in "".join(
        text for _style, text in views[-2].renderable.fragments
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("command", "expected"),
    (
        (
            "/今天天气",
            "Unrecognized command '/今天天气'. "
            'Type "/" for a list of supported commands.',
        ),
        (
            "/",
            "Choose a slash command from the menu or type its full name.",
        ),
    ),
)
async def test_dispatcher_handles_invalid_slash_without_model(
    command,
    expected,
) -> None:
    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch(command)

    assert action is DispatchAction.HANDLED
    assert "".join(
        text for _style, text in views[-1].renderable.fragments
    ) == expected


@pytest.mark.anyio
@pytest.mark.parametrize("command", [published.MODE, published.HOME])
async def test_linked_missing_tool_service_runtime_download_ends_current_command(
    monkeypatch,
    command,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    context = object()
    linked = Mock(return_value=True)
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
        service_runtime=SimpleNamespace(require_context=lambda: context),
        execution=SimpleNamespace(is_service_linked=linked),
    )
    foreground = SimpleNamespace(
        start=Mock(),
        wait=AsyncMock(),
    )
    confirm = AsyncMock(return_value=True)
    monkeypatch.setattr(
        dispatch_module,
        "service_runtime_asset_missing",
        lambda received: received is context,
    )
    monkeypatch.setattr(dispatch_module, "confirm_runtime_download", confirm)
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        SimpleNamespace(),
        foreground,
    )

    action = await dispatcher.dispatch(command)

    assert action is DispatchAction.HANDLED
    confirm.assert_awaited_once_with(dispatcher.runtime, context)
    foreground.start.assert_called_once()
    foreground.wait.assert_awaited_once_with()
    linked.assert_called_once_with()


@pytest.mark.anyio
async def test_tool_service_link_remains_the_explicit_connection_command() -> None:
    state = SimpleNamespace(invalidate_workspace=Mock())
    foreground = SimpleNamespace(
        start_tool_service_link=Mock(),
        wait=AsyncMock(),
    )
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        state,
        foreground,
    )

    action = await dispatcher.dispatch(published.LINK)

    assert action is DispatchAction.HANDLED
    foreground.start_tool_service_link.assert_called_once_with()
    foreground.wait.assert_awaited_once_with()
    state.invalidate_workspace.assert_called_once_with()


@pytest.mark.anyio
@pytest.mark.parametrize("command", [published.MODE, published.HOME])
async def test_unlinked_tool_service_command_skips_runtime_lookup(
    monkeypatch,
    command,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    views = []
    foreground = SimpleNamespace(start=Mock(), wait=AsyncMock())
    runtime_context = Mock(side_effect=AssertionError("must not inspect runtime"))
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        service_runtime=SimpleNamespace(require_context=runtime_context),
        execution=SimpleNamespace(is_service_linked=lambda: False),
    )
    choose = AsyncMock()
    monkeypatch.setattr(dispatch_module, "choose_tool_service_profile", choose)
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        SimpleNamespace(),
        foreground,
    )

    action = await dispatcher.dispatch(command)

    assert action is DispatchAction.HANDLED
    foreground.start.assert_not_called()
    choose.assert_not_awaited()
    runtime_context.assert_not_called()
    status = next(view for view in views if view.type == "tui.tool_service.status")
    assert "".join(
        text for _style, text in status.renderable.fragments
    ) == "• Local MCP is not connected"
    hint_style = next(
        style
        for style, text in status.renderable.fragments
        if text == "Local MCP is not connected"
    )
    assert "bold" not in hint_style


@pytest.mark.anyio
async def test_unlinked_tool_service_stop_reports_not_connected() -> None:
    views = []
    state = SimpleNamespace(invalidate_workspace=Mock())
    foreground = SimpleNamespace(start=Mock(), wait=AsyncMock())
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        execution=SimpleNamespace(is_service_linked=lambda: False),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        state,
        foreground,
    )

    action = await dispatcher.dispatch(published.STOP)

    assert action is DispatchAction.HANDLED
    foreground.start.assert_not_called()
    foreground.wait.assert_not_awaited()
    state.invalidate_workspace.assert_not_called()
    status = next(view for view in views if view.type == "tui.tool_service.status")
    assert "".join(text for _style, text in status.renderable.fragments) == (
        "• Local MCP is not connected"
    )


def test_unlinked_tool_service_unlink_reports_already_unlinked() -> None:
    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        execution=SimpleNamespace(
            is_service_linked=lambda: False,
            unlink_service=Mock(),
        ),
    )

    tool_service.unlink_tool_service_runtime(host)

    host.execution.unlink_service.assert_called_once_with()
    status = next(view for view in views if view.type == "tui.tool_service.status")
    assert "".join(text for _style, text in status.renderable.fragments) == (
        "• Local MCP already unlinked"
    )


def test_linked_tool_service_unlink_reports_unlinked() -> None:
    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        execution=SimpleNamespace(
            is_service_linked=lambda: True,
            unlink_service=Mock(),
        ),
    )

    tool_service.unlink_tool_service_runtime(host)

    host.execution.unlink_service.assert_called_once_with()
    status = next(view for view in views if view.type == "tui.tool_service.status")
    assert "".join(text for _style, text in status.renderable.fragments) == (
        "• Local MCP unlinked"
    )


def test_tool_service_home_uses_transport_base_url_when_manager_url_is_empty() -> None:
    host = SimpleNamespace(
        service_runtime=SimpleNamespace(
            manager=SimpleNamespace(url=""),
        ),
    )

    assert tool_service.tool_service_runtime_home_url(host) == transport_config.BASE_URL


@pytest.mark.anyio
async def test_tool_service_mode_changes_filter_only_for_linked_runtime(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    views = []
    context = object()
    state = SimpleNamespace(invalidate_workspace=Mock())
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        service_runtime=SimpleNamespace(require_context=lambda: context),
        execution=SimpleNamespace(
            is_service_linked=lambda: True,
            tool_profile_for_turn=lambda: "app",
            set_service_tool_profile=Mock(),
        ),
    )
    choose = AsyncMock(return_value="api")
    monkeypatch.setattr(
        dispatch_module,
        "service_runtime_asset_missing",
        lambda _context: False,
    )
    monkeypatch.setattr(dispatch_module, "choose_tool_service_profile", choose)
    runtime = TuiRuntime()
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        state,
        TuiRuntime(),
    )

    action = await dispatcher.dispatch(published.MODE)

    assert action is DispatchAction.HANDLED
    choose.assert_awaited_once_with(runtime, "app")
    host.execution.set_service_tool_profile.assert_called_once_with("api")
    state.invalidate_workspace.assert_called_once_with()
    result = next(view for view in views if view.type == "tui.tool_service.status")
    assert "".join(
        text for _style, text in result.renderable.fragments
    ) == "• Tool filter set to api"


@pytest.mark.anyio
async def test_new_conversation_clears_structured_prompt_draft() -> None:
    views = []
    state = SimpleNamespace(clear_pending_prompt_extras=Mock())
    attach = SimpleNamespace(clear_pending_attachments=Mock())
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        attach=attach,
        conversation=_conversation(
            reset=AsyncMock(return_value={
                "cid": "cid_new_12345678",
                "sid": "sid_new_1_abcdef",
            }),
        ),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        TuiRuntime(),
        state,
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/new")

    assert action is DispatchAction.HANDLED
    state.clear_pending_prompt_extras.assert_called_once_with()
    attach.clear_pending_attachments.assert_called_once_with()
    result = next(view for view in views if view.type == "tui.output")
    assert "".join(
        text for _style, text in result.renderable.fragments
    ) == "• New conversation"
    assert result.renderable.fragments[0][0] == ""
    assert "dim" not in result.renderable.fragments[0][0]
    assert "dim" not in result.renderable.fragments[-1][0]


@pytest.mark.anyio
async def test_archive_confirmation_matches_codex_menu_contract() -> None:
    runtime = SimpleNamespace(select_menu=AsyncMock(return_value=False))

    assert await confirm_archive_session(runtime) is False

    request = runtime.select_menu.await_args.args[0]
    assert request.title == "Archive this session?"
    assert request.title_accent_suffix == ""
    assert request.status == "Archive the current session and exit."
    assert request.body == (
        f"Are you sure? This will archive the current session "
        f"and exit {const.APP_DESC}",
    )
    assert request.footer_hint == STANDARD_MENU_FOOTER_HINT
    assert request.selected == 0
    assert request.description_layout is MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW
    assert [(option.value, option.label, option.detail) for option in request.options] == [
        (False, "No, don't archive", "Return to the current session"),
        (True, "Yes, archive and exit", "Archive this session now"),
    ]


@pytest.mark.anyio
async def test_delete_confirmation_matches_codex_menu_contract() -> None:
    runtime = SimpleNamespace(select_menu=AsyncMock(return_value=False))

    assert await confirm_delete_session(
        runtime,
        cid="cid-delete",
        sid="sid-delete",
    ) is False

    request = runtime.select_menu.await_args.args[0]
    assert request.title == "Delete this session?"
    assert request.status == ""
    assert request.body == ("Cannot be undone. Subagent threads will also be deleted.",)
    assert request.footer_hint == STANDARD_MENU_FOOTER_HINT
    assert request.selected == 0
    assert request.description_layout is MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW
    assert [(option.value, option.label, option.detail) for option in request.options] == [
        (False, "No, keep this session", "Return to the current session"),
        (True, "Yes, delete and exit", "Permanently delete this session now"),
    ]


@pytest.mark.anyio
async def test_delete_command_cancels_before_mutating_session(monkeypatch) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    delete_current = AsyncMock()
    conversation = _conversation(
        cid="cid-delete",
        sid="sid-delete",
        delete_current=delete_current,
    )
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=Mock()),
        ),
        conversation=conversation,
        lifecycle=SimpleNamespace(request_stop=Mock()),
    )
    confirm = AsyncMock(return_value=False)
    monkeypatch.setattr(dispatch_module, "confirm_delete_session", confirm)
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/delete")

    assert action is DispatchAction.HANDLED
    confirm.assert_awaited_once_with(
        dispatcher.runtime,
        cid="cid-delete",
        sid="sid-delete",
    )
    delete_current.assert_not_awaited()


@pytest.mark.anyio
async def test_delete_command_submits_once_and_exits_after_complete(monkeypatch) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    result = SessionDeletionResult("deleted", request_id="delete-test")
    delete_current = AsyncMock(return_value=result)
    conversation = _conversation(
        cid="cid-delete",
        sid="sid-delete",
        delete_current=delete_current,
    )
    lifecycle = SimpleNamespace(request_stop=Mock())
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=Mock()),
        ),
        conversation=conversation,
        lifecycle=lifecycle,
    )
    monkeypatch.setattr(
        dispatch_module,
        "confirm_delete_session",
        AsyncMock(return_value=True),
    )
    callbacks: list[typing.Callable[[SessionDeletionResult], None]] = []
    factories: list[typing.Callable[[], typing.Awaitable[SessionDeletionResult]]] = []

    async def wait() -> None:
        callbacks[0](await factories[0]())

    foreground = SimpleNamespace(
        start=Mock(side_effect=lambda _key, factory, **kwargs: (
            factories.append(factory),
            callbacks.append(kwargs["on_succeeded"]),
        )),
        wait=AsyncMock(side_effect=wait),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(begin_operation_status=AsyncMock()),
        SimpleNamespace(),
        foreground,
    )

    action = await dispatcher.dispatch("/delete")

    assert action is DispatchAction.EXIT
    delete_current.assert_awaited_once()
    assert delete_current.await_args.args[:2] == ("cid-delete", "sid-delete")
    assert delete_current.await_args.args[2].startswith("delete_")
    lifecycle.request_stop.assert_called_once_with()
    dispatcher.runtime.begin_operation_status.assert_not_awaited()
    assert foreground.start.call_args.kwargs.get("activity_kind") is None


@pytest.mark.anyio
async def test_delete_command_rechecks_identity_after_confirmation(monkeypatch) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    delete_current = AsyncMock()
    conversation = _conversation(
        cid="cid-delete",
        sid="sid-delete",
        delete_current=delete_current,
    )

    async def confirm_and_switch(*_args, **_kwargs) -> bool:
        conversation.sid = "sid-switched"
        return True

    monkeypatch.setattr(
        dispatch_module,
        "confirm_delete_session",
        confirm_and_switch,
    )
    views: list[object] = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        conversation=conversation,
        lifecycle=SimpleNamespace(request_stop=Mock()),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/delete")

    assert action is DispatchAction.HANDLED
    delete_current.assert_not_awaited()

    output_text = "".join(
        text
        for view in views
        if getattr(view, "renderable", None) is not None
        for _style, text in view.renderable.fragments
    )
    assert "session changed while confirmation was open" in output_text


@pytest.mark.anyio
@pytest.mark.parametrize("value", ("/delete wrong", "/delete recover", "/delete recover bad/id", "/delete recover id extra"))
async def test_delete_recovery_rejects_invalid_arguments_without_requests(value) -> None:
    host = SimpleNamespace(frontend=SimpleNamespace(application=SimpleNamespace(emit=Mock())))
    foreground = SimpleNamespace(start=Mock())
    dispatcher = TuiCommandDispatcher(host, SimpleNamespace(), SimpleNamespace(), foreground)
    assert await dispatcher.dispatch(value) is DispatchAction.HANDLED
    foreground.start.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize("retired", (True, False))
async def test_delete_recovery_uses_saved_request_and_only_exits_retired_current(retired) -> None:
    conversation = SimpleNamespace(
        recover_delete=AsyncMock(return_value=SessionDeletionResult("deleted", request_id="delete_saved", threads_deleted=True)),
        delete_session=AsyncMock(), session_retired=retired,
    )
    host = SimpleNamespace(
        conversation=conversation, lifecycle=SimpleNamespace(request_stop=Mock()),
        frontend=SimpleNamespace(application=SimpleNamespace(emit=Mock())),
    )
    callbacks, factories = [], []

    async def wait():
        callbacks[0](await factories[0]())

    foreground = SimpleNamespace(
        start=Mock(side_effect=lambda _name, factory, **kwargs: (
            factories.append(factory), callbacks.append(kwargs["on_succeeded"]),
        )), wait=wait,
    )
    dispatcher = TuiCommandDispatcher(
        host, SimpleNamespace(begin_operation_status=AsyncMock()), SimpleNamespace(), foreground,
    )
    action = await dispatcher.dispatch("/delete recover delete_saved")
    assert action is (DispatchAction.EXIT if retired else DispatchAction.HANDLED)
    conversation.recover_delete.assert_awaited_once_with("delete_saved")
    conversation.delete_session.assert_not_awaited()
    assert host.lifecycle.request_stop.call_count == int(retired)


@pytest.mark.anyio
async def test_archive_command_cancels_before_mutating_session(monkeypatch) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        conversation=_conversation(),
    )
    confirm = AsyncMock(return_value=False)
    monkeypatch.setattr(dispatch_module, "confirm_archive_session", confirm)
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/archive")

    assert action is DispatchAction.HANDLED
    confirm.assert_awaited_once_with(dispatcher.runtime)
    host.conversation.archive_current.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("failure", "expected"),
    (
        (
            LookupError("conversation session is not started"),
            "■ A thread must start before it can be archived.",
        ),
        (
            RuntimeError("failed to archive session"),
            "■ Failed to archive current thread: failed to archive session",
        ),
    ),
)
async def test_archive_command_uses_codex_failure_messages(
    monkeypatch,
    failure,
    expected,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        conversation=_conversation(
            archive_current=AsyncMock(side_effect=failure),
        ),
    )
    monkeypatch.setattr(
        dispatch_module,
        "confirm_archive_session",
        AsyncMock(return_value=True),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        SimpleNamespace(),
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/archive")

    assert action is DispatchAction.HANDLED
    result = next(view for view in views if view.renderable is not None)
    assert "".join(text for _style, text in result.renderable.fragments) == expected


@pytest.mark.anyio
async def test_new_conversation_failure_uses_fresh_session_error_notice() -> None:
    views = []
    state = SimpleNamespace(clear_pending_prompt_extras=Mock())
    attach = SimpleNamespace(clear_pending_attachments=Mock())
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        attach=attach,
        conversation=_conversation(
            reset=AsyncMock(side_effect=RuntimeError("boom")),
        ),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        TuiRuntime(),
        state,
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/new")

    assert action is DispatchAction.HANDLED
    assert not state.clear_pending_prompt_extras.called
    assert not attach.clear_pending_attachments.called
    result = next(
        view for view in views
        if view.renderable is not None
    )
    assert "".join(
        text for _style, text in result.renderable.fragments
    ) == "■ Failed to start a fresh session: boom"


@pytest.mark.anyio
async def test_named_new_conversation_persists_title_without_result_copy() -> None:
    state = SimpleNamespace(
        clear_pending_prompt_extras=Mock(),
    )
    attach = SimpleNamespace(clear_pending_attachments=Mock())
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
        attach=attach,
        conversation=_conversation(),
    )
    runtime = SimpleNamespace(
        append_block=Mock(),
        terminal_width=80,
    )
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        state,
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/new review-auth")

    assert action is DispatchAction.HANDLED
    host.conversation.reset.assert_awaited_once_with(
        reason="command:/new",
        source="tui:new",
        title="review-auth",
    )


@pytest.mark.anyio
async def test_resume_conversation_clears_structured_prompt_draft(
    monkeypatch,
    tmp_path,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    record = {
        "cid": "cid_old_12345678",
        "sid": "sid_old_1_abcdef",
    }
    state = SimpleNamespace(
        clear_pending_prompt_extras=Mock(), refresh_preferences=AsyncMock(), apply_prompt_context=Mock(),
    )
    attach = SimpleNamespace(clear_pending_attachments=Mock())
    read_transcript = Mock(return_value=())
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
        attach=attach,
        history_workspace="D:/workspace",
        conversation=_conversation(
            recent=Mock(return_value=[record]),
            read_transcript=read_transcript,
            resume=AsyncMock(return_value=record),
        ),
    )
    monkeypatch.setattr(
        dispatch_module,
        "choose_history_session",
        AsyncMock(return_value=record),
    )
    runtime = SimpleNamespace(
        terminal_width=80,
        hyperlinks_enabled=False,
        terminal_capabilities=DEGRADED_TERMINAL_CAPABILITIES,
        replace_transcript=Mock(),
    )
    from frontends.tui.features import resume as resume_module
    runtime.context = SimpleNamespace(workspace_label=str(tmp_path))
    host.frontend.runtime = runtime
    host.history_workspace = str(tmp_path)
    host.settings = SimpleNamespace(
        config=ConfigSession(ConfigStore(tmp_path / "config.toml"), workspace=tmp_path),
        permissions=preset_permissions("auto"),
    )
    monkeypatch.setattr(resume_module, "require_tui_runtime", lambda value: value)
    monkeypatch.setattr(resume_module, "preload_tui_prompt_context", AsyncMock())
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        state,
        SimpleNamespace(),
    )

    await dispatcher._resume_conversation()

    state.clear_pending_prompt_extras.assert_called_once_with()
    attach.clear_pending_attachments.assert_called_once_with()
    assert state.permissions == host.settings.permissions
    read_transcript.assert_called_once_with(record["sid"])
    restored = runtime.replace_transcript.call_args.args[0]
    assert len(restored) == 1
    assert restored[0].kind == "notice"


@pytest.mark.anyio
async def test_resume_conversation_opens_picker_for_empty_snapshot(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    choose = AsyncMock(return_value=None)
    runtime = SimpleNamespace(
        terminal_capabilities=DEGRADED_TERMINAL_CAPABILITIES,
    )
    resume = AsyncMock()
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
        history_workspace="D:/workspace",
        conversation=_conversation(
            recent=Mock(return_value=[]),
            resume=resume,
        ),
    )
    monkeypatch.setattr(dispatch_module, "choose_history_session", choose)
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        SimpleNamespace(),
        SimpleNamespace(),
    )

    await dispatcher._resume_conversation()

    call = choose.await_args
    assert call.args == (runtime, [])
    assert call.kwargs["filter_workspace"] == "D:/workspace"
    assert isinstance(
        call.kwargs["preview_loader"],
        dispatch_module.HistoryResumePreviewLoader,
    )
    resume.assert_not_awaited()


@pytest.mark.anyio
async def test_resume_picker_activates_row_only_after_history_restores_it() -> None:
    host = SimpleNamespace(frontend=SimpleNamespace(application=Mock()), conversation=_conversation())
    dispatcher = TuiCommandDispatcher(host, Mock(), SimpleNamespace(), SimpleNamespace())
    row = ResumeRow(
        cid="cid_old_12345678",
        sid="sid_old_1_abcdef",
        title="Archived",
        workspace="D:/workspace",
        source="tui",
        created_at_ms=1,
        updated_at_ms=1,
        status=ResumeSessionStatus.ARCHIVED,
    )
    unarchive = host.conversation.history.unarchive
    unarchive.side_effect = LookupError("session not found")
    with pytest.raises(LookupError, match="session not found"):
        await dispatcher._unarchive_resume_row(row)
    assert row.status is ResumeSessionStatus.ARCHIVED

    unarchive.reset_mock(side_effect=True)
    restored = await dispatcher._unarchive_resume_row(row)

    unarchive.assert_called_once_with(cid=row.cid, sid=row.sid)
    assert restored.key == row.key
    assert restored.status is ResumeSessionStatus.ACTIVE


@pytest.mark.anyio
async def test_failed_resume_keeps_current_transcript(monkeypatch, tmp_path) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    record = {
        "cid": "cid_old_12345678",
        "sid": "sid_old_1_abcdef",
    }
    runtime = SimpleNamespace(
        terminal_width=80,
        hyperlinks_enabled=False,
        terminal_capabilities=DEGRADED_TERMINAL_CAPABILITIES,
        replace_transcript=Mock(),
    )
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
        attach=SimpleNamespace(clear_pending_attachments=Mock()),
        history_workspace="D:/workspace",
        conversation=_conversation(
            recent=Mock(return_value=[record]),
            read_transcript=Mock(return_value=()),
            resume=AsyncMock(return_value=None),
        ),
    )
    monkeypatch.setattr(
        dispatch_module,
        "choose_history_session",
        AsyncMock(return_value=record),
    )
    from frontends.tui.features import resume as resume_module
    host.frontend.runtime = runtime
    host.history_workspace = str(tmp_path)
    host.settings = SimpleNamespace(
        config=ConfigSession(ConfigStore(tmp_path / "config.toml"), workspace=tmp_path),
        permissions=preset_permissions("auto"),
    )
    monkeypatch.setattr(resume_module, "require_tui_runtime", lambda value: value)
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        SimpleNamespace(clear_pending_prompt_extras=Mock()),
        SimpleNamespace(),
    )

    await dispatcher._resume_conversation()

    runtime.replace_transcript.assert_not_called()
    host.conversation.resume.assert_awaited_once()


@pytest.mark.anyio
async def test_resumed_transcript_supports_export_and_backtrack(
    monkeypatch,
    tmp_path: Path,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    record = {
        "cid": "cid_old_12345678",
        "sid": "sid_old_1_abcdef",
    }

    def entry(event, actor, payload):
        return TranscriptEntry(
            timestamp="2026-08-03T00:00:00.000Z",
            event=event,
            session_id=record["sid"],
            turn_id="turn_one",
            actor=actor,
            payload=payload,
        )

    entries = (
        entry(
            "message.created",
            "user",
            {
                "content": "inspect the workspace",
                "attachments": [{"filename": "notes.txt"}],
                "extras": {"selection": "src/app.py"},
            },
        ),
        entry(
            "tool.started",
            "tool",
            {
                "call_id": "call_1",
                "name": "shell_command",
                "arguments": {"command": "pwd"},
            },
        ),
        entry(
            "tool.completed",
            "tool",
            {
                "call_id": "call_1",
                "result": {
                    "ok": True,
                    "text": "needle workspace",
                    "attachments": [],
                    "data": {"output": "needle workspace"},
                },
            },
        ),
        entry(
            "message.created",
            "assistant",
            {"content": "**Needle found**"},
        ),
    )
    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        attach=SimpleNamespace(clear_pending_attachments=Mock()),
        history_workspace="D:/workspace",
        conversation=_conversation(
            recent=Mock(return_value=[record]),
            read_transcript=Mock(return_value=entries),
            resume=AsyncMock(return_value=record),
        ),
    )
    state = SimpleNamespace(
        clear_pending_prompt_extras=Mock(), refresh_preferences=AsyncMock(), apply_prompt_context=Mock(),
    )
    runtime = TuiRuntime()
    from frontends.tui.features import resume as resume_module
    host.frontend.runtime = runtime
    host.history_workspace = str(tmp_path)
    host.settings = SimpleNamespace(
        config=ConfigSession(ConfigStore(tmp_path / "config.toml"), workspace=tmp_path),
        permissions=preset_permissions("auto"),
    )
    monkeypatch.setattr(resume_module, "preload_tui_prompt_context", AsyncMock())
    monkeypatch.setattr(
        dispatch_module,
        "choose_history_session",
        AsyncMock(return_value=record),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        state,
        SimpleNamespace(),
    )

    await dispatcher._resume_conversation()

    assert [block.kind for block in runtime.document.blocks] == [
        "user",
        "operation",
        "assistant",
    ]
    assert sum(
        block.kind == "operation" for block in runtime.document.blocks
    ) == 1

    runtime.toggle_transcript_overlay()
    overlay = runtime.screen.transcript_overlay
    assert overlay.active
    assert "Needle found" in "".join(
        text for _style, text in overlay.fragments()
    )

    exported = TranscriptExporter(tmp_path).export(
        runtime.document.transcript_snapshot().committed_cells,
        "resumed.md",
    )
    exported_text = exported.path.read_text(encoding="utf-8")
    assert exported_text.count("pwd") == 1
    assert exported_text.count("needle workspace") == 1
    assert "**Needle found**" in exported_text

    assert runtime.apply_transcript_backtrack(
        TranscriptBacktrackRequest(
            turn_id="turn_one",
            prompt="inspect the workspace revised",
        )
    )
    assert runtime.document.blocks == []
    assert runtime.screen.input.buffer.text == "inspect the workspace revised"


def test_successful_plain_fork_clears_structured_prompt_draft() -> None:
    state = SimpleNamespace(clear_pending_prompt_extras=Mock())
    attach = SimpleNamespace(clear_pending_attachments=Mock())
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(
                emit=lambda _view: None,
                viewport=SimpleNamespace(width=80),
            ),
        ),
        attach=attach,
    )
    dispatcher = TuiCommandDispatcher(
        host,
        SimpleNamespace(),
        state,
        SimpleNamespace(),
    )
    status = ForkLiveStatus()
    status.completed(1)

    dispatcher._finish_conversation_fork(status)

    state.clear_pending_prompt_extras.assert_called_once_with()
    attach.clear_pending_attachments.assert_called_once_with()


@pytest.mark.anyio
async def test_dispatcher_routes_hooks_to_the_management_surface(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    runtime = SimpleNamespace()
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
    )
    manage = AsyncMock()
    monkeypatch.setattr(dispatch_module, "manage_hooks", manage)
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        SimpleNamespace(),
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/hooks")

    assert action is DispatchAction.HANDLED
    manage.assert_awaited_once_with(runtime, host)


@pytest.mark.anyio
async def test_dispatcher_routes_agent_to_the_management_surface(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    runtime = SimpleNamespace()
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
    )
    manage = AsyncMock()
    monkeypatch.setattr(dispatch_module, "manage_agents", manage)
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        SimpleNamespace(),
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/agent")

    assert action is DispatchAction.HANDLED
    manage.assert_awaited_once_with(runtime, host)


@pytest.mark.anyio
async def test_dispatcher_routes_listener_status_to_stable_output(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    runtime = SimpleNamespace()
    host = SimpleNamespace(
        subscription=SimpleNamespace(current=None),
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=Mock()),
        ),
    )
    render = Mock()
    monkeypatch.setattr(
        dispatch_module,
        "render_listener_status",
        render,
    )
    foreground = SimpleNamespace(
        start_listener=Mock(),
        wait=AsyncMock(),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        SimpleNamespace(),
        foreground,
    )

    action = await dispatcher.dispatch("/listen status")

    assert action is DispatchAction.HANDLED
    render.assert_called_once_with(host)
    foreground.start_listener.assert_not_called()
    foreground.wait.assert_not_awaited()


@pytest.mark.anyio
async def test_dispatcher_runs_listener_action_selected_from_bare_menu(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    runtime = TuiRuntime()
    host = SimpleNamespace(
        subscription=SimpleNamespace(current=None),
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=Mock()),
        ),
    )
    choose = AsyncMock(return_value="start")
    monkeypatch.setattr(
        dispatch_module,
        "choose_listener_action",
        choose,
    )
    foreground = SimpleNamespace(
        start_listener=Mock(),
        wait=AsyncMock(),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        SimpleNamespace(),
        foreground,
    )

    action = await dispatcher.dispatch("/listen")

    assert action is DispatchAction.HANDLED
    choose.assert_awaited_once_with(runtime, host)
    foreground.start_listener.assert_called_once_with("start")
    foreground.wait.assert_awaited_once_with()


@pytest.mark.anyio
async def test_dispatcher_closes_listener_menu_without_starting_action(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=Mock()),
        ),
    )
    choose = AsyncMock(return_value=None)
    monkeypatch.setattr(
        dispatch_module,
        "choose_listener_action",
        choose,
    )
    foreground = SimpleNamespace(
        start_listener=Mock(),
        wait=AsyncMock(),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        TuiRuntime(),
        SimpleNamespace(),
        foreground,
    )

    action = await dispatcher.dispatch("/listen")

    assert action is DispatchAction.HANDLED
    foreground.start_listener.assert_not_called()
    foreground.wait.assert_not_awaited()


@pytest.mark.anyio
async def test_dispatcher_routes_mailbox_to_summary_menu() -> None:
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=Mock()),
        ),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        TuiRuntime(),
        SimpleNamespace(),
        SimpleNamespace(),
    )
    dispatcher.mailbox.open = AsyncMock()

    action = await dispatcher.dispatch("/mailbox")

    assert action is DispatchAction.HANDLED
    dispatcher.mailbox.open.assert_awaited_once_with()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("command", "expected_action"),
    (("/listen start", "start"), ("/listen stop", "stop")),
)
async def test_dispatcher_runs_listener_transition_as_foreground_task(
    command,
    expected_action,
) -> None:
    foreground = SimpleNamespace(
        start_listener=Mock(),
        wait=AsyncMock(),
    )
    host = SimpleNamespace(
        subscription=SimpleNamespace(current=None),
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=Mock()),
        ),
    )
    dispatcher = TuiCommandDispatcher(
        host,
        TuiRuntime(),
        SimpleNamespace(),
        foreground,
    )

    action = await dispatcher.dispatch(command)

    assert action is DispatchAction.HANDLED
    foreground.start_listener.assert_called_once_with(expected_action)
    foreground.wait.assert_awaited_once_with()


@pytest.mark.anyio
async def test_dispatcher_opens_agent_panel_without_interrupting(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    menu_called = asyncio.Event()
    runtime = TuiRuntime()
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
    )

    async def open_menu(received_runtime, received_host):
        assert received_runtime is runtime
        assert received_host is host
        menu_called.set()

    monkeypatch.setattr(dispatch_module, "manage_agents", open_menu)
    foreground = SimpleNamespace()

    def start(_label, factory):
        runtime.start_background_task(factory(), name="test agents menu")
        return True

    foreground.start = start
    foreground.handle_stream_command = lambda *_args: False
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        SimpleNamespace(),
        foreground,
    )
    cancelled = []

    handled = dispatcher.handle_stream_command(
        "/agent",
        lambda: cancelled.append(True) or True,
    )
    await asyncio.wait_for(menu_called.wait(), timeout=1)

    assert handled
    assert cancelled == []


@pytest.mark.anyio
async def test_dispatcher_opens_copy_picker_as_stream_input_barrier(
    monkeypatch,
) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    menu_called = asyncio.Event()
    runtime = TuiRuntime()
    host = SimpleNamespace(
        conversation=SimpleNamespace(
            assistant_reply_snapshot=lambda: AssistantReplySnapshot.from_source(
                "response"
            ),
        ),
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
    )

    async def open_picker(received_runtime, received_host):
        assert received_runtime is runtime
        assert received_host is host
        menu_called.set()

    monkeypatch.setattr(
        dispatch_module,
        "copy_last_assistant_reply",
        open_picker,
    )
    foreground = SimpleNamespace()

    def start(_label, factory):
        runtime.start_background_task(factory(), name="test copy picker")
        return True

    foreground.start = start
    foreground.handle_stream_command = lambda *_args: False
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        SimpleNamespace(),
        foreground,
    )
    cancelled = []

    handled = dispatcher.handle_stream_command(
        "/copy",
        lambda: cancelled.append(True) or True,
    )
    await asyncio.wait_for(menu_called.wait(), timeout=1)

    assert handled
    assert cancelled == []


@pytest.mark.anyio
async def test_dispatcher_routes_skills_to_the_picker(monkeypatch) -> None:
    from frontends.tui.session import dispatch as dispatch_module

    runtime = SimpleNamespace()
    config_session = SimpleNamespace()
    host = SimpleNamespace(
        skill_catalog=AsyncMock(return_value=()),
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=lambda _view: None),
        ),
        settings=SimpleNamespace(config=config_session),
    )
    choose = AsyncMock()
    monkeypatch.setattr(dispatch_module, "choose_skill", choose)
    dispatcher = TuiCommandDispatcher(
        host,
        runtime,
        SimpleNamespace(),
        SimpleNamespace(),
    )

    action = await dispatcher.dispatch("/skills")

    assert action is DispatchAction.HANDLED
    choose.assert_awaited_once_with(runtime, config_session, ())


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("result", "error", "expected"),
    [
        (True, None, "■ Local MCP ready"),
        (None, AppError("startup timeout"), "■ Local MCP failed\n  └ startup timeout"),
        (
            None,
            RuntimeError("process exited"),
            "■ Local MCP failed\n  └ RuntimeError: process exited",
        ),
    ],
)
async def test_tool_service_link_result_is_committed_to_tui(
    monkeypatch,
    result,
    error,
    expected,
) -> None:
    views = []
    host = SimpleNamespace(
        execution=SimpleNamespace(is_service_linked=lambda: False),
        frontend=SimpleNamespace(
            application=SimpleNamespace(
                emit=views.append,
                viewport=SimpleNamespace(width=80),
            ),
        ),
    )
    prepare = (
        AsyncMock(side_effect=error)
        if error
        else AsyncMock(return_value=result)
    )
    monkeypatch.setattr(tool_service, "prepare_tui_service_runtime", prepare)

    try:
        linked = await tool_service.link_tool_service_runtime(host)
    except (AppError, Exception) as captured:
        tool_service.render_tool_service_link_failure(host, captured)
    else:
        tool_service.render_tool_service_link_result(host, linked)

    prepare.assert_awaited_once_with(
        host,
        "app",
        download_confirmed=False,
    )
    status = next(view for view in views if view.type == "tui.tool_service.status")
    assert status.renderable.plain_text == expected


@pytest.mark.anyio
async def test_tool_service_link_switches_profile_without_restarting(
    monkeypatch,
) -> None:
    host = SimpleNamespace(
        execution=SimpleNamespace(
            is_service_linked=lambda: True,
            set_service_tool_profile=Mock(),
        ),
    )
    prepare = AsyncMock()
    monkeypatch.setattr(tool_service, "prepare_tui_service_runtime", prepare)

    linked = await tool_service.link_tool_service_runtime(host, "api")

    assert linked is True
    host.execution.set_service_tool_profile.assert_called_once_with("api")
    prepare.assert_not_awaited()


@pytest.mark.anyio
async def test_tool_service_home_opens_only_when_already_linked(monkeypatch) -> None:
    host = SimpleNamespace(
        execution=SimpleNamespace(is_service_linked=lambda: True),
        service_runtime=SimpleNamespace(
            manager=SimpleNamespace(url="http://127.0.0.1:9000"),
        ),
    )
    open_url = AsyncMock()
    monkeypatch.setattr(tool_service.FileAssist, "open_url", open_url)

    url = await tool_service.open_tool_service_home(host)

    assert url == "http://127.0.0.1:9000"
    open_url.assert_awaited_once_with(url)


@pytest.mark.anyio
async def test_tool_service_home_does_not_start_an_unlinked_runtime() -> None:
    host = SimpleNamespace(
        execution=SimpleNamespace(is_service_linked=lambda: False),
    )

    with pytest.raises(AppError, match="Local MCP is not connected"):
        await tool_service.open_tool_service_home(host)


def test_tool_service_home_success_uses_browser_status() -> None:
    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
    )

    tool_service.render_tool_service_home_result(host, "http://127.0.0.1:9000")

    status = next(view for view in views if view.renderable is not None)
    assert "".join(text for _style, text in status.renderable.fragments) == (
        "• Opened http://127.0.0.1:9000 in your browser."
    )
    assert status.renderable.fragments[0][0] == prompt_style(BODY_STYLE)
    assert status.renderable.fragments[1][0] == prompt_style(BRIGHT_STYLE)


def test_tool_service_link_skip_is_silent() -> None:
    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
    )

    tool_service.render_tool_service_link_result(host, False)

    assert views == []


@pytest.mark.anyio
async def test_tool_service_mode_menu_uses_current_profile() -> None:
    runtime = TuiRuntime()
    runtime.select_menu = AsyncMock(return_value="api")

    selected = await tool_service.choose_tool_service_profile(runtime, "app")

    assert selected == "api"
    request = runtime.select_menu.await_args.args[0]
    assert request.title == "Update Local Tool Mode"
    assert request.title_accent_suffix == ""
    assert request.status == (
        "Choose the tool filter used by the connected local MCP server."
    )
    assert [option.value for option in request.options] == ["app", "api"]
    assert request.selected == 0
    assert request.view_id == "tool_service:tool-mode"
    assert request.help_text == ""
    assert request.footer_hint == STANDARD_MENU_FOOTER_HINT
    assert (
        request.description_layout
        is MenuDescriptionLayout.STACK_BELOW_WHEN_NARROW
    )
    assert request.options[0].is_current


@pytest.mark.anyio
async def test_tool_service_runtime_download_does_not_start_or_link(monkeypatch) -> None:
    runtime = TuiRuntime()
    context = object()
    ensure = AsyncMock(return_value=True)
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=runtime),
        execution=SimpleNamespace(link_service=Mock()),
    )
    monkeypatch.setattr(tool_service, "ensure_service_runtime_asset", ensure)

    downloaded = await tool_service.download_service_runtime(host, context)

    assert downloaded is True
    ensure.assert_awaited_once()
    assert ensure.await_args.args == (context,)
    assert ensure.await_args.kwargs["explicit_upgrade"] is False
    assert isinstance(
        ensure.await_args.kwargs["progress"],
        tool_service.TuiUpgradeProgress,
    )
    host.execution.link_service.assert_not_called()


@pytest.mark.anyio
async def test_tool_service_runtime_setup_menu_uses_command_description() -> None:
    runtime = TuiRuntime()
    runtime.select_menu = AsyncMock(return_value=False)

    confirmed = await tool_service.confirm_runtime_download(
        runtime,
        SimpleNamespace(app_desc="Sample"),
    )

    assert confirmed is False
    request = runtime.select_menu.await_args.args[0]
    assert request.title == "Local Tool Setup"
    assert request.title_accent_suffix == ""
    assert request.status == (
        "Download the local runtime required for MCP tools."
    )


def test_tool_service_home_failure_uses_browser_failure_status() -> None:
    views = []
    host = SimpleNamespace(
        frontend=SimpleNamespace(
            application=SimpleNamespace(emit=views.append),
        ),
        service_runtime=SimpleNamespace(
            manager=SimpleNamespace(url="http://127.0.0.1:9000"),
        ),
    )

    tool_service.render_tool_service_home_failure(host, AppError("open failed"))

    status = next(view for view in views if view.type == "tui.tool_service.status")
    text = "".join(text for _style, text in status.renderable.fragments)
    assert text == (
        "■ Failed to open browser for http://127.0.0.1:9000: open failed"
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (None, "■ Local MCP stopped"),
        (
            AppError("port cleanup failed"),
        "■ Local MCP stop failed\n  └ port cleanup failed",
        ),
    ],
)
async def test_tool_service_stop_commits_one_final_status(error, expected) -> None:
    views = []
    stop_runtime = AsyncMock(side_effect=error)
    host = SimpleNamespace(
        activity=SimpleNamespace(enabled=False),
        service_runtime=SimpleNamespace(stop=stop_runtime),
        execution=SimpleNamespace(unlink_service=Mock()),
        frontend=SimpleNamespace(
            runtime=TuiRuntime(),
            application=SimpleNamespace(
                emit=views.append,
                viewport=SimpleNamespace(width=80),
            ),
        ),
    )

    try:
        result = await tool_service.stop_tool_service_runtime(host)
    except (AppError, Exception) as captured:
        await host.frontend.runtime.end_activity_status(
            "operation",
            settle=False,
        )
        tool_service.render_tool_service_stop_failure(host, captured)
    else:
        await host.frontend.runtime.end_activity_status(
            "operation",
            settle=False,
        )
        tool_service.render_tool_service_stop_result(host, result)

    statuses = [view for view in views if view.type == "tui.tool_service.status"]
    assert len(statuses) == 1
    assert statuses[0].renderable.plain_text == expected
    host.execution.unlink_service.assert_called_once_with()
    stop_runtime.assert_awaited_once_with()


@pytest.mark.anyio
@pytest.mark.parametrize("command,target",[("/web","https://example.test/chat"),("/web connect","http://127.0.0.1:8765/agent")])
async def test_web_command_opens_the_declared_destination(monkeypatch,command,target):
    from frontends.tui.session import dispatch as dispatch_module
    opened = AsyncMock()
    monkeypatch.setattr(dispatch_module.FileAssist,"open_url",opened)
    host = SimpleNamespace(frontend=SimpleNamespace(application=SimpleNamespace(emit=Mock())),
                           subscription=SimpleNamespace(current=SimpleNamespace(web_url="https://example.test/chat")))
    dispatcher = TuiCommandDispatcher(host,SimpleNamespace(),SimpleNamespace(),SimpleNamespace(),
                                      configuration_service_url=lambda:"http://127.0.0.1:8765")
    assert await dispatcher.dispatch(command) is DispatchAction.HANDLED
    opened.assert_awaited_once_with(target)


def _completions(text: str):
    return list(SlashCommandCompleter().get_completions(
        Document(text=text, cursor_position=len(text)),
        CompleteEvent(completion_requested=True),
    ))


def _slash_completions(text: str):
    return SlashCommandCompleter().slash_completions(
        Document(text=text, cursor_position=len(text))
    )
