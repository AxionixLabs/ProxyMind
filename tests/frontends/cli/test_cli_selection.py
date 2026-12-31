# -*- coding: utf-8 -*-

"""验证 CLI 会话选择、恢复和分支交互。

这些场景共享同一选择状态机，维持整体可避免重复且分歧的交互桩。
"""

import asyncio
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from agent.application.views.context_usage import SessionExitSnapshot
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore
from metadata import const

from frontends.cli import (
    bootstrap,
    entry,
)
from frontends.cli import dispatch as cli_dispatch
from frontends.cli import frontend as cli_frontend
from frontends.cli.commands import (
    AgentListenCommand,
    CliCommand,
    CliInvocation,
    CompletionCommand,
    DoctorCommand,
    ExecCommand,
    InteractiveCommand,
    McpAddCommand,
    McpGetCommand,
    McpListCommand,
    McpRemoveCommand,
    McpSetEnabledCommand,
    McpServerCommand,
    ResumeCommand,
    RuntimeUpgradeCommand,
    SessionArchiveCommand,
)
from frontends.cli.frontend import (
    resolve_cli_design,
    resolve_cli_frontend,
)
from frontends.cli.help import (
    ANSI_ACCENT,
    ANSI_HEADER,
    ANSI_MUTED
)
from frontends.cli.arguments import create_cli_parser
from frontends.cli.parser import (
    parse_cli_command,
    parse_cli_invocation
)
from agent.harness.hooks.registry import HookRegistry
from agent.harness.process_lifecycle import ProcessLifecycle
from agent.ports import ProtocolCommandClient
from agent.ports.conversation import ConversationHistoryPort
from frontends.cli.selection import OutputMode, resolve_cli_output_mode
from frontends.cli.dispatch import run_selected_command
from agent.application.turns.run_result import RunResult
from agent.application import TurnApplication
from agent.harness.sessions.owner import SessionRuntimeOwner
from frontends.runtime import PassiveFrontendRuntime
from frontends.output.application import ConsoleApplicationSink
from frontends.output.application import JsonApplicationSink
from frontends.tui.core.runtime import TuiRuntime
from infrastructure.config.paths import ApplicationLayout
from infrastructure.config.schema import ConfigOverride
from frontends.terminal.capabilities import DEGRADED_TERMINAL_CAPABILITIES
from agent.domain.policies import preset_permissions
from infrastructure.errors import AppError
from tests.fixtures import public_identifiers as published


def _runtime_services() -> SimpleNamespace:
    """构造 bootstrap 单测使用的显式进程服务。"""
    return SimpleNamespace(
        environment_capability=SimpleNamespace(clear_cache=Mock()),
        create_hook_registry=lambda **kwargs: HookRegistry(**kwargs),
        create_turn_application=Mock(),
        protocol_client=Mock(spec=ProtocolCommandClient),
        tool_service_capability=None,
    )


@pytest.fixture
def root_turn_adapter(monkeypatch) -> AsyncMock:
    """替换 CLI 直接依赖的根轮次用例。"""
    turn_runner = AsyncMock()
    monkeypatch.setattr(cli_dispatch, "run_root_turn", turn_runner)
    return turn_runner


@pytest.fixture(autouse=True)
def injected_turn_application(monkeypatch) -> None:
    """为无完整 Controller 的 CLI 单测注入 Session runtime。"""
    monkeypatch.setattr(
        cli_dispatch,
        "TurnApplication",
        lambda: TurnApplication(runtime_factory=SessionRuntimeOwner),
    )


@pytest.fixture(autouse=True)
def frozen_environment_snapshot(monkeypatch) -> dict[str, object]:
    """固定 CLI 提交边界捕获的环境事实。"""
    snapshot = {"snapshot_id": "envsnap_cli"}
    monkeypatch.setattr(
        cli_dispatch,
        "capture_active_turn_environment",
        Mock(return_value=snapshot),
    )
    return snapshot


def _lifecycle(exit_code: int = 0) -> ProcessLifecycle:
    """创建指定初始退出码的应用生命周期。"""
    lifecycle = ProcessLifecycle()
    lifecycle.set_exit_code(exit_code)
    return lifecycle


def test_gravity_option_is_removed() -> None:
    parser = create_cli_parser()

    assert "--gravity" not in parser.format_help()
    with pytest.raises(SystemExit):
        parser.parse_args(["--gravity", "archive"])


def test_attach_option_is_removed() -> None:
    parser = create_cli_parser()

    assert "--attach" not in parser.format_help()
    with pytest.raises(SystemExit):
        parser.parse_args(["exec", "hello", "--attach", "report.pdf"])


@pytest.mark.parametrize("option", ("--chat", "--fast", "--xtra", "--agent"))
def test_legacy_entry_options_are_removed(option: str) -> None:
    parser = create_cli_parser()

    with pytest.raises(SystemExit):
        parser.parse_args([option])


def test_cli_parser_returns_typed_commands() -> None:
    assert parse_cli_command([]) == InteractiveCommand()
    assert parse_cli_command(["exec", "hello"]) == ExecCommand(prompt="hello")
    assert parse_cli_command(["resume"]) == ResumeCommand()
    assert parse_cli_command(["archive", "sid_archive_1_abcdef"]) == SessionArchiveCommand(
        action="archive",
        target="sid_archive_1_abcdef",
    )
    assert parse_cli_command(["unarchive", "A saved session"]) == SessionArchiveCommand(
        action="unarchive",
        target="A saved session",
    )
    assert parse_cli_command(["completion"]) == CompletionCommand()
    assert parse_cli_command([
        "completion",
        "powershell",
    ]) == CompletionCommand(shell="powershell")
    assert parse_cli_command([
        "resume",
        "--last",
        "continue with the review",
        "--all",
        "--include-non-interactive",
        "--model",
        "review-model",
    ]) == ResumeCommand(
        prompt="continue with the review",
        model="review-model",
        last=True,
        all_workspaces=True,
        include_non_interactive=True,
    )
    assert parse_cli_command([
        "exec",
        "hello",
        "--json",
        "--dangerously-bypass-hook-trust",
        published.SERVICE_OPTION,
        "--image",
        "screen.png",
        "--model",
        "exec-model",
    ]) == ExecCommand(
        prompt="hello",
        images=("screen.png",),
        model="exec-model",
        output_format="json",
        tool_service_profile="app",
        bypass_hook_trust=True,
    )


@pytest.mark.parametrize(
    ("arguments", "expected"),
    (
        ([published.SERVICE_OPTION], InteractiveCommand(tool_service_profile="app")),
        (["-H"], InteractiveCommand(tool_service_profile="app")),
        ([published.SERVICE_OPTION, "api"], InteractiveCommand(tool_service_profile="api")),
        (["-H", "api"], InteractiveCommand(tool_service_profile="api")),
        (
            [published.SERVICE_OPTION, "initial task"],
            InteractiveCommand(prompt="initial task", tool_service_profile="app"),
        ),
        (
            ["-H", "initial task"],
            InteractiveCommand(prompt="initial task", tool_service_profile="app"),
        ),
        (
            ["exec", "inspect", published.SERVICE_OPTION],
            ExecCommand(prompt="inspect", tool_service_profile="app"),
        ),
        (
            ["exec", "inspect", published.SERVICE_OPTION, "app"],
            ExecCommand(prompt="inspect", tool_service_profile="app"),
        ),
        (
            ["exec", "inspect", published.SERVICE_OPTION, "api"],
            ExecCommand(prompt="inspect", tool_service_profile="api"),
        ),
        (
            ["exec", published.SERVICE_OPTION, "inspect"],
            ExecCommand(prompt="inspect", tool_service_profile="app"),
        ),
        (
            ["exec", published.SERVICE_OPTION, "api", "inspect"],
            ExecCommand(prompt="inspect", tool_service_profile="api"),
        ),
        (
            ["resume", f"{published.SERVICE_OPTION}=api"],
            ResumeCommand(tool_service_profile="api"),
        ),
        (
            ["agent", "listen", published.SERVICE_OPTION, "api"],
            AgentListenCommand(tool_service_profile="api"),
        ),
    ),
)
def test_tool_service_profile_is_parsed_across_runtime_commands(
    arguments,
    expected,
) -> None:
    assert parse_cli_command(arguments) == expected


def test_tool_service_profile_rejects_unknown_explicit_value() -> None:
    with pytest.raises(SystemExit):
        parse_cli_command(["exec", "inspect", f"{published.SERVICE_OPTION}=other"])
    with pytest.raises(SystemExit):
        parse_cli_command(["exec", "inspect", "-H=other"])


def test_permission_options_are_process_level_config_overrides() -> None:
    invocation = parse_cli_invocation([
        "exec",
        "hello",
        "--sandbox",
        "workspace-write",
        "--ask-for-approval",
        "on-request",
    ])

    assert invocation.command == ExecCommand(prompt="hello")
    assert invocation.config_overrides == (
        ConfigOverride(("sandbox_mode",), "workspace-write"),
        ConfigOverride(("approval_policy",), "on-request"),
    )


def test_legacy_access_option_is_removed() -> None:
    with pytest.raises(SystemExit):
        parse_cli_command(["exec", "hello", "--access", "full"])
    assert parse_cli_command(["agent", "listen"]) == AgentListenCommand()
    assert parse_cli_command(["upgrade", published.SERVICE_COMPONENT]) == RuntimeUpgradeCommand()
    assert parse_cli_command(["doctor"]) == DoctorCommand()
    assert parse_cli_command(["doctor", "--json"]) == DoctorCommand(
        output_format="json"
    )
    assert parse_cli_command(["mcp-server"]) == McpServerCommand()


def test_old_tool_service_upgrade_path_is_removed() -> None:
    with pytest.raises(SystemExit):
        parse_cli_command([published.SERVICE_COMPONENT, "upgrade"])


def test_batch_command_is_removed() -> None:
    with pytest.raises(SystemExit):
        parse_cli_command(["batch", "cases.md", "--mode", "chat"])


def test_shared_runtime_options_merge_across_exec_command_boundary() -> None:
    assert parse_cli_command([
        "--image",
        "root.png",
        "--model",
        "root-model",
        "exec",
        "inspect",
        "--image",
        "first.png,second.png",
        "--model",
        "exec-model",
    ]) == ExecCommand(
        prompt="inspect",
        images=("root.png", "first.png", "second.png"),
        model="exec-model",
    )


def test_exec_alias_and_image_before_prompt_are_supported() -> None:
    assert parse_cli_command([
        "e",
        "--image",
        "screen.png",
        "inspect",
    ]) == ExecCommand(
        prompt="inspect",
        images=("screen.png",),
    )


def test_shared_runtime_options_propagate_to_resume() -> None:
    assert parse_cli_command([
        "--image",
        "screen.png",
        "--model",
        "review-model",
        "resume",
        "--last",
        "continue",
    ]) == ResumeCommand(
        prompt="continue",
        images=("screen.png",),
        model="review-model",
        last=True,
    )


def test_cli_help_uses_unified_plain_layout(monkeypatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    help_text = create_cli_parser().format_help()

    assert help_text.startswith(
        f"{const.APP_DESC} CLI\n\n"
        "If no subcommand is specified, options will be forwarded to the "
        "interactive CLI.\n\n"
        f"Usage: {published.COMMAND} [OPTIONS] [PROMPT]\n"
        f"       {published.COMMAND} [OPTIONS] <COMMAND> [ARGS]\n"
    )
    assert "\nCommands:\n  exec" in help_text
    assert "\n  help            Print this message or the help" in help_text
    assert "\n  upgrade         Manage runtime component upgrades" in help_text
    assert "\n    listen" not in help_text
    assert f"\n    {published.SERVICE_COMPONENT}" not in help_text
    assert "\nOptions:\n  -c, --config <key=value>" in help_text
    assert "\n          Print version\n" in help_text
    assert "-V, --version" in help_text
    assert "positional arguments" not in help_text
    assert "optional arguments" not in help_text
    assert "\x1b[" not in help_text


def test_cli_help_separates_argument_and_option_blocks(
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit) as exit_info:
        create_cli_parser().parse_args(["exec", "--help"])

    assert exit_info.value.code == 0
    exec_help = capsys.readouterr().out
    assert (
        "  [PROMPT]\n"
        "          Task instructions; use '-' or a pipe to read from standard input\n\n"
        "Options:"
    ) in exec_help
    assert "\n  --mode " not in exec_help
    root_help = create_cli_parser().format_help()
    normalized_root_help = " ".join(root_help.split())
    assert (
        "-s, --sandbox <SANDBOX_MODE> Select the sandbox policy to use when "
        "executing model-generated shell commands [possible values: "
        "read-only, workspace-write, danger-full-access]"
    ) in normalized_root_help
    assert (
        "-a, --ask-for-approval <APPROVAL_POLICY> Configure when the model "
        "requires human approval before executing a command Possible values: "
        "- untrusted: Only run \"trusted\" commands (e.g. ls, cat, sed) "
        "without asking for user approval. Will escalate to the user if the "
        "model proposes a command that is not in the \"trusted\" set "
        "- on-request: The model decides when to ask the user for approval "
        "- never: Never ask for user approval. Execution failures are "
        "immediately returned to the model"
    ) in normalized_root_help
    assert "Possible values:\n          - untrusted:" in root_help
    assert f"-H, {published.SERVICE_OPTION} [<PROFILE>]" in root_help
    assert "When PROFILE is omitted, app is used" in root_help


def test_cli_help_uses_accent_and_muted_terminal_colors(monkeypatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("FORCE_COLOR", "1")

    help_text = create_cli_parser().format_help()

    assert f"{ANSI_ACCENT}{const.APP_DESC} CLI" in help_text
    assert f"{ANSI_HEADER}Commands:" in help_text
    assert f"{ANSI_MUTED}If no subcommand is specified" in help_text
    assert f"{ANSI_MUTED}Run a task non-interactively" in help_text


def test_no_color_overrides_forced_help_color(monkeypatch) -> None:
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("NO_COLOR", "1")

    assert "\x1b[" not in create_cli_parser().format_help()


@pytest.mark.parametrize("flag", ("-h", "--help"))
def test_root_help_flags_share_output(monkeypatch, capsys, flag: str) -> None:
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit) as exit_info:
        create_cli_parser().parse_args([flag])

    assert exit_info.value.code == 0
    assert capsys.readouterr().out.startswith(
        f"{const.APP_DESC} CLI\n\n"
    )


def test_root_help_does_not_expose_removed_flow_command(monkeypatch, capsys) -> None:
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit) as exit_info:
        parse_cli_command(["--help"])

    assert exit_info.value.code == 0
    assert "flow" not in capsys.readouterr().out.lower()


@pytest.mark.parametrize(
    ("arguments", "usage"),
    (
        (("exec", "--help"), f"Usage: {published.COMMAND} exec [OPTIONS] [PROMPT]"),
        (
            ("resume", "--help"),
            f"Usage: {published.RESUME} [OPTIONS] [SESSION_ID] [PROMPT]",
        ),
        (("agent", "--help"), f"Usage: {published.COMMAND} agent <COMMAND> [ARGS]"),
        (("agent", "listen", "--help"), f"Usage: {published.COMMAND} agent listen [OPTIONS]"),
        (("upgrade", "--help"), f"Usage: {published.COMMAND} upgrade <COMPONENT> [ARGS]"),
        (("upgrade", published.SERVICE_COMPONENT, "--help"), f"Usage: {published.COMMAND} upgrade {published.SERVICE_COMPONENT} [OPTIONS]"),
        (("doctor", "--help"), f"Usage: {published.COMMAND} doctor [OPTIONS]"),
        (
            ("completion", "--help"),
            f"Usage: {published.COMMAND} completion [OPTIONS] [SHELL]",
        ),
        (("mcp-server", "--help"), f"Usage: {published.COMMAND} mcp-server [OPTIONS]"),
        (("help", "--help"), f"Usage: {published.COMMAND} help [COMMAND]..."),
    ),
)
def test_subcommand_help_uses_stable_usage(
    monkeypatch,
    capsys,
    arguments: tuple[str, ...],
    usage: str,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit) as exit_info:
        create_cli_parser().parse_args(arguments)

    assert exit_info.value.code == 0
    assert usage in capsys.readouterr().out


@pytest.mark.parametrize(
    ("arguments", "usage"),
    (
        (("help",), f"Usage: {published.COMMAND} [OPTIONS]"),
        (("help", "exec"), f"Usage: {published.COMMAND} exec [OPTIONS] [PROMPT]"),
        (("help", "agent"), f"Usage: {published.COMMAND} agent <COMMAND> [ARGS]"),
        (
            ("help", "agent", "listen"),
            f"Usage: {published.COMMAND} agent listen [OPTIONS]",
        ),
        (
            ("help", "upgrade", published.SERVICE_COMPONENT),
            f"Usage: {published.COMMAND} upgrade {published.SERVICE_COMPONENT} [OPTIONS]",
        ),
    ),
)
def test_help_command_resolves_command_paths(
    monkeypatch,
    capsys,
    arguments: tuple[str, ...],
    usage: str,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit) as exit_info:
        parse_cli_command(arguments)

    assert exit_info.value.code == 0
    assert usage in capsys.readouterr().out


def test_help_command_rejects_unknown_path(monkeypatch, capsys) -> None:
    monkeypatch.setenv("NO_COLOR", "1")

    with pytest.raises(SystemExit) as exit_info:
        parse_cli_command(["help", "missing"])

    assert exit_info.value.code == 2
    assert "unknown help topic: missing" in capsys.readouterr().err


def test_process_entry_parses_command_once(monkeypatch, tmp_path) -> None:
    command = ExecCommand(prompt="inspect")
    invocation = CliInvocation(command=command)
    parse = Mock(return_value=invocation)
    route = AsyncMock(return_value=0)

    monkeypatch.setattr(entry, "parse_cli_invocation", parse)
    monkeypatch.setattr(entry, "main", route)

    result = entry.run(
        entry_file=str(tmp_path / "main.py"),
        arguments=["exec", "inspect"],
    )

    assert result == 0
    parse.assert_called_once_with(["exec", "inspect"])
    route.assert_awaited_once_with(
        command,
        entry_file=str(tmp_path / "main.py"),
        config_overrides=(),
        config_profile=None,
        working_directory=None,
        runtime_services=None,
    )


@pytest.mark.parametrize("arguments", [
    ["-C", "D:/target", "resume", "--last"],
    ["resume", "--last", "--cd", "D:/target"],
    ["--cd=D:/target", "resume", "--last"],
    ["-CD:/target", "resume", "--last"],
    ["resume", "--last", "-C=D:/target"],
])
def test_resume_explicit_directory_is_a_process_option(arguments) -> None:
    invocation = parse_cli_invocation(arguments)
    assert invocation.command == ResumeCommand(last=True)
    assert invocation.working_directory == "D:/target"


@pytest.mark.parametrize("arguments", [
    ["--cd", ""], ["--cd", "a", "--cd", "b"], ["--cd", "a", "doctor"],
])
def test_directory_override_rejects_invalid_invocations(arguments) -> None:
    with pytest.raises(SystemExit):
        parse_cli_invocation(arguments)


def test_exec_reads_prompt_from_standard_input() -> None:
    command = parse_cli_command(
        ["exec", "-"],
        input_stream=StringIO("inspect the workspace\n"),
    )

    assert command == ExecCommand(prompt="inspect the workspace")


def test_exec_appends_piped_stdin_to_prompt_argument() -> None:
    command = parse_cli_command(
        ["exec", "summarize this"],
        input_stream=StringIO("command output\n"),
    )

    assert command == ExecCommand(
        prompt=(
            "summarize this\n\n"
            "<stdin>\n"
            "command output\n"
            "</stdin>"
        ),
    )


@pytest.mark.anyio
async def test_direct_cli_command_forwards_images_to_initial_request(
    root_turn_adapter,
) -> None:
    run_result = RunResult(status="completed", assistant_text="done")
    attachments = [{"kind": "image", "data_url": "data:image/png;base64,AA=="}]
    attach = SimpleNamespace(
        add_pending_attachments=Mock(),
        consume_pending_attachments=Mock(return_value=attachments),
    )
    root_turn_adapter.return_value = run_result
    host = SimpleNamespace(
        attach=attach,
        conversation=SimpleNamespace(
            permissions=preset_permissions("auto"),
        ),
        lifecycle=_lifecycle(99),
        history_workspace=".",
    )
    command = ExecCommand(
        prompt="hello",
        images=("screen.png",),
    )

    protocol_client = Mock(spec=ProtocolCommandClient)
    result = await run_selected_command(
        host,
        command,
        protocol_client=protocol_client,
    )

    assert result is run_result
    assert host.lifecycle.exit_code == 0
    attach.add_pending_attachments.assert_called_once_with("screen.png")
    attach.consume_pending_attachments.assert_called_once_with()
    root_turn_adapter.assert_awaited_once_with(
        host,
        message="hello",
        attachments=attachments,
        exec_env={"snapshot_id": "envsnap_cli"},
    )


@pytest.mark.anyio
async def test_direct_cli_command_applies_temporary_model_override(
    root_turn_adapter,
) -> None:
    run_result = RunResult(status="completed", assistant_text="done")
    fresh_pref_config = AsyncMock(return_value={
        "primary": {
            "model": "configured-model",
            "enabled": True,
        },
    })
    root_turn_adapter.return_value = run_result
    host = SimpleNamespace(
        conversation=SimpleNamespace(
            fresh_pref_config=fresh_pref_config,
            permissions=preset_permissions("auto"),
        ),
        lifecycle=_lifecycle(99),
        history_workspace=".",
    )

    result = await run_selected_command(
        host,
        ExecCommand(prompt="hello", model="exec-model"),
        protocol_client=Mock(spec=ProtocolCommandClient),
    )

    assert result is run_result
    fresh_pref_config.assert_awaited_once_with(ttl_sec=0.0)
    root_turn_adapter.assert_awaited_once_with(
        host,
        pref_config={
            "primary": {
                "model": "exec-model",
                "enabled": True,
            },
        },
        message="hello",
        attachments=[],
        exec_env={"snapshot_id": "envsnap_cli"},
    )


@pytest.mark.anyio
async def test_resume_last_uses_existing_tui_session_loop(monkeypatch, tmp_path) -> None:
    from frontends.tui.features import resume as runtime_module
    from frontends.tui.features import resume as history_module

    monkeypatch.setattr(runtime_module, "preload_tui_prompt_context", AsyncMock())

    record = {
        "cid": "cid_test_12345678",
        "sid": "sid_test_1_abcdef",
    }
    metadata = dict(record)
    events = []
    replay_blocks = (object(),)
    runtime = SimpleNamespace(
        terminal_width=80,
        hyperlinks_enabled=True,
        terminal_capabilities=DEGRADED_TERMINAL_CAPABILITIES,
        replace_transcript=Mock(
            side_effect=lambda _blocks: events.append("replace")
        ),
    )
    load_history_transcript = Mock(
        side_effect=lambda *_args, **_kwargs: (
            events.append("load") or replay_blocks
        ),
    )
    resume_conversation = AsyncMock(
        side_effect=lambda *_args, **_kwargs: (
            events.append("resume") or metadata
        ),
    )
    run_tui_loop = AsyncMock(
        side_effect=lambda *_args, **_kwargs: events.append("run")
    )
    attachments = Mock()
    recent = Mock(return_value=[record])
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=object()),
        history_workspace=str(tmp_path),
        settings=SimpleNamespace(config=ConfigSession(ConfigStore(tmp_path / "config.toml"), workspace=tmp_path)),
        conversation=SimpleNamespace(
            cid=None, sid=None,
            history=SimpleNamespace(recent=recent),
            permissions=preset_permissions("auto"),
            resume=resume_conversation,
        ),
        attach=SimpleNamespace(add_pending_attachments=attachments),
        subscription=SimpleNamespace(close=AsyncMock()),
        lifecycle=_lifecycle(),
    )
    monkeypatch.setattr(
        runtime_module,
        "require_tui_runtime",
        Mock(return_value=runtime),
    )
    monkeypatch.setattr(
        history_module,
        "load_history_transcript",
        load_history_transcript,
    )
    monkeypatch.setattr(
        "frontends.tui.session.loop.run_tui_loop",
        run_tui_loop,
    )

    protocol_client = Mock(spec=ProtocolCommandClient)
    result = await run_selected_command(
        host,
        ResumeCommand(
            prompt="continue",
            images=("screen.png",),
            model="review-model",
            last=True,
        ),
        protocol_client=protocol_client,
    )

    assert result is None
    recent.assert_called_once_with(
        workspace=str(tmp_path),
        sources=("review", "tui", "tui:resume"),
        limit=1,
        status="active",
    )
    load_history_transcript.assert_called_once_with(
        host,
        record["sid"],
        terminal_width=80,
        hyperlinks=True,
        terminal_capabilities=DEGRADED_TERMINAL_CAPABILITIES,
        record=record,
    )
    resume_conversation.assert_called_once_with(
        record,
        source="tui:resume",
    )
    runtime.replace_transcript.assert_called_once_with(replay_blocks)
    attachments.assert_called_once_with("screen.png")
    run_tui_loop.assert_awaited_once()
    args, kwargs = run_tui_loop.await_args
    assert args == (host,)
    assert callable(kwargs.pop("turn_runner"))
    assert kwargs.pop("protocol_client") is protocol_client
    assert kwargs == {
        "initial_prompt": "continue",
        "initial_images": ("screen.png",),
        "initial_model": "review-model",
    }
    host.subscription.close.assert_awaited_once_with()
    assert events == ["resume", "load", "replace", "run"]


@pytest.mark.anyio
async def test_failed_cli_resume_does_not_replace_transcript(monkeypatch, tmp_path) -> None:
    from frontends.tui.features import resume as runtime_module
    from frontends.tui.features import resume as history_module

    record = {
        "cid": "cid_test_12345678",
        "sid": "sid_test_1_abcdef",
    }
    runtime = SimpleNamespace(
        terminal_width=80,
        hyperlinks_enabled=False,
        terminal_capabilities=DEGRADED_TERMINAL_CAPABILITIES,
        replace_transcript=Mock(),
    )
    run_tui_loop = AsyncMock()
    resume = AsyncMock(return_value=None)
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=object()),
        history_workspace=str(tmp_path),
        settings=SimpleNamespace(config=ConfigSession(ConfigStore(tmp_path / "config.toml"), workspace=tmp_path)),
        conversation=SimpleNamespace(
            cid=None, sid=None,
            history=SimpleNamespace(recent=Mock(return_value=[record])),
            permissions=preset_permissions("auto"),
            resume=resume,
        ),
        lifecycle=_lifecycle(),
    )
    monkeypatch.setattr(
        runtime_module,
        "require_tui_runtime",
        Mock(return_value=runtime),
    )
    load_history_transcript = Mock(return_value=(object(),))
    monkeypatch.setattr(
        history_module,
        "load_history_transcript",
        load_history_transcript,
    )
    monkeypatch.setattr(
        "frontends.tui.session.loop.run_tui_loop",
        run_tui_loop,
    )

    with pytest.raises(AppError, match="Session could not be resumed"):
        await run_selected_command(
            host,
            ResumeCommand(last=True),
            protocol_client=Mock(spec=ProtocolCommandClient),
        )

    load_history_transcript.assert_not_called()
    runtime.replace_transcript.assert_not_called()
    run_tui_loop.assert_not_awaited()


@pytest.mark.anyio
async def test_interactive_cli_resume_opens_picker_for_empty_snapshot(
    monkeypatch,
) -> None:
    from frontends.cli import dispatch as dispatch_module
    from frontends.tui.core import runtime as runtime_module
    from frontends.tui.features import history as history_module

    runtime = SimpleNamespace(
        terminal_capabilities=DEGRADED_TERMINAL_CAPABILITIES,
    )
    choose = AsyncMock(return_value=None)
    recent = Mock(return_value=[])
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=object()),
        history_workspace=r"D:\workspace",
        conversation=SimpleNamespace(
            history=SimpleNamespace(recent=recent),
        ),
    )
    monkeypatch.setattr(
        runtime_module,
        "require_tui_runtime",
        Mock(return_value=runtime),
    )
    monkeypatch.setattr(history_module, "choose_history_session", choose)

    selected = await dispatch_module._select_resume_session(
        host,
        ResumeCommand(),
    )

    assert selected is None
    recent.assert_called_once_with(
        workspace=None,
        sources=("review", "tui", "tui:resume"),
        limit=200,
    )
    call = choose.await_args
    assert call.args == (runtime, [])
    assert call.kwargs["filter_workspace"] == r"D:\workspace"
    assert not call.kwargs["show_workspace"]
    assert isinstance(
        call.kwargs["preview_loader"],
        history_module.HistoryResumePreviewLoader,
    )


@pytest.mark.anyio
async def test_interactive_cli_picker_restores_an_archived_session() -> None:
    async def restore(request):
        return await request.unarchive_session(request.rows[0])

    ids = {"cid": "cid_old_12345678", "sid": "sid_old_1_abcdef"}
    history = Mock(spec=ConversationHistoryPort)
    history.recent.return_value = [{**ids, "status": "archived"}]
    history.unarchive.return_value = {**ids, "status": "active"}
    runtime = Mock(spec=TuiRuntime)
    runtime.terminal_capabilities = DEGRADED_TERMINAL_CAPABILITIES
    runtime.view_resume_picker.side_effect = restore
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=runtime),
        history_workspace="D:/workspace",
        conversation=SimpleNamespace(history=history),
    )

    selected = await cli_dispatch._select_resume_session(host, ResumeCommand())

    history.unarchive.assert_called_once_with(**ids)
    assert selected == {**ids, "status": "active"}


@pytest.mark.anyio
async def test_resume_last_empty_snapshot_keeps_direct_error() -> None:
    from frontends.cli import dispatch as dispatch_module

    recent = Mock(return_value=[])
    host = SimpleNamespace(
        history_workspace="D:/workspace",
        conversation=SimpleNamespace(
            history=SimpleNamespace(recent=recent),
        ),
    )

    with pytest.raises(AppError, match="No resumable sessions were found"):
        await dispatch_module._select_resume_session(
            host,
            ResumeCommand(last=True),
        )


@pytest.mark.anyio
async def test_resume_explicit_id_is_independent_of_workspace_and_source() -> None:
    from frontends.cli.dispatch import _select_resume_session

    record = {"cid": "cid_test_12345678", "sid": "sid_test_1_abcdef"}
    find = Mock(return_value=record)
    host = SimpleNamespace(
        history_workspace="D:/another-project",
        conversation=SimpleNamespace(history=SimpleNamespace(find=find)),
    )
    assert await _select_resume_session(host, ResumeCommand(session_id=record["sid"])) == record
    find.assert_called_once_with(record["sid"], workspace=None, sources=None, status="active")


@pytest.mark.anyio
async def test_agent_listen_without_factory_stops_before_opening_a_terminal() -> None:
    services = SimpleNamespace(create_subscription_runtime=None)
    with pytest.raises(AppError, match="缺少订阅运行时配置"):
        await entry.main(AgentListenCommand(), runtime_services=services)


@pytest.mark.anyio
async def test_agent_listen_owns_listener_for_tui_session(monkeypatch) -> None:
    listener = object()
    run_tui_loop = AsyncMock()
    subscription = SimpleNamespace(
        start=Mock(return_value=listener),
        close=AsyncMock(),
    )
    host = SimpleNamespace(
        local_sessions=Mock(),
        attach=SimpleNamespace(add_pending_attachments=Mock()),
        conversation=SimpleNamespace(
            permissions=preset_permissions("auto"),
        ),
        subscription=subscription,
    )
    monkeypatch.setattr(
        "frontends.tui.session.loop.run_tui_loop",
        run_tui_loop,
    )

    protocol_client = Mock(spec=ProtocolCommandClient)
    result = await run_selected_command(
        host,
        AgentListenCommand(),
        protocol_client=protocol_client,
    )

    assert result is None
    subscription.start.assert_called_once_with()
    run_tui_loop.assert_awaited_once()
    args, kwargs = run_tui_loop.await_args
    assert args == (host,)
    assert callable(kwargs.pop("turn_runner"))
    assert kwargs == {
        "initial_prompt": None,
        "initial_images": (),
        "initial_model": None,
        "protocol_client": protocol_client,
    }
    subscription.close.assert_awaited_once_with()


@pytest.mark.anyio
async def test_agent_listen_stops_listener_when_tui_fails(monkeypatch) -> None:
    subscription = SimpleNamespace(
        start=Mock(),
        close=AsyncMock(),
    )
    host = SimpleNamespace(
        conversation=SimpleNamespace(
            permissions=preset_permissions("auto"),
        ),
        subscription=subscription,
    )
    monkeypatch.setattr(
        "frontends.tui.session.loop.run_tui_loop",
        AsyncMock(side_effect=RuntimeError("TUI failed")),
    )

    with pytest.raises(RuntimeError, match="TUI failed"):
        await run_selected_command(
            host,
            AgentListenCommand(),
            protocol_client=Mock(spec=ProtocolCommandClient),
        )

    subscription.close.assert_awaited_once_with()


@pytest.mark.anyio
async def test_failed_exec_sets_nonzero_exit_code(root_turn_adapter) -> None:
    run_result = RunResult(status="failed", error="request failed")
    root_turn_adapter.return_value = run_result
    host = SimpleNamespace(
        conversation=SimpleNamespace(
            permissions=preset_permissions("auto"),
        ),
        lifecycle=_lifecycle(),
        history_workspace=".",
    )

    result = await run_selected_command(
        host,
        ExecCommand(prompt="hello"),
        protocol_client=Mock(spec=ProtocolCommandClient),
    )

    assert result is run_result
    assert host.lifecycle.exit_code == 1


@pytest.mark.anyio
async def test_exec_exit_code_comes_from_agent_event_projection(
    monkeypatch,
) -> None:
    run_result = RunResult(status="completed", assistant_text="done")
    submit = AsyncMock(return_value=SimpleNamespace(
        value=run_result,
        projection=SimpleNamespace(exit_code=7, status="projected"),
    ))
    close = AsyncMock()
    observe = Mock()
    monkeypatch.setattr(cli_dispatch, "observe", observe)
    monkeypatch.setattr(
        cli_dispatch,
        "TurnApplication",
        Mock(return_value=SimpleNamespace(submit=submit, close=close)),
    )
    host = SimpleNamespace(
        conversation=SimpleNamespace(
            permissions=preset_permissions("auto"),
        ),
        lifecycle=_lifecycle(),
        history_workspace=".",
    )

    result = await run_selected_command(
        host,
        ExecCommand(prompt="hello"),
        protocol_client=Mock(spec=ProtocolCommandClient),
    )

    assert result is run_result
    assert host.lifecycle.exit_code == 7
    submit.assert_awaited_once()
    close.assert_awaited_once_with(cancel_running=True)
    assert observe.call_args_list[-1].kwargs["outcome"] == "projected"


@pytest.mark.anyio
async def test_exec_uses_durable_runtime_composition_for_real_layout(
    monkeypatch,
    tmp_path,
) -> None:
    run_result = RunResult(status="completed", assistant_text="done")
    submit = AsyncMock(return_value=SimpleNamespace(
        value=run_result,
        projection=SimpleNamespace(exit_code=0, status="completed"),
    ))
    close = AsyncMock()
    application = SimpleNamespace(submit=submit, close=close)
    open_application = Mock(return_value=application)
    derive_session = Mock(return_value="cli_session_stable")
    db_path = tmp_path / "runtime.db"
    coordinates = {"cid": "cid-online", "sid": "sid-online"}
    monkeypatch.setattr(cli_dispatch, "agent_runtime_db_path", lambda: db_path)
    monkeypatch.setattr(cli_dispatch, "derive_local_session_id", derive_session)
    host = SimpleNamespace(
        application_layout=object(),
        conversation=SimpleNamespace(
            permissions=preset_permissions("auto"),
            snapshot=Mock(return_value=coordinates),
        ),
        lifecycle=_lifecycle(),
        history_workspace=".",
    )

    result = await run_selected_command(
        host,
        ExecCommand(prompt="hello"),
        protocol_client=Mock(spec=ProtocolCommandClient),
        turn_application_factory=open_application,
    )

    submitted_command = submit.await_args.args[0]
    assert result is run_result
    assert submitted_command.session_id == "cli_session_stable"
    assert submitted_command.environment_snapshot_value() == {
        "snapshot_id": "envsnap_cli",
    }
    open_application.assert_called_once_with(db_path)
    derive_session.assert_called_once_with("cli", coordinates)
    close.assert_awaited_once_with(cancel_running=True)


@pytest.mark.anyio
async def test_exec_requires_explicit_turn_application_factory_for_real_layout() -> None:
    host = SimpleNamespace(
        application_layout=object(),
        conversation=SimpleNamespace(
            permissions=preset_permissions("auto"),
        ),
        lifecycle=_lifecycle(),
        history_workspace=".",
    )

    with pytest.raises(
        RuntimeError,
        match="CLI turn application factory is required",
    ):
        await run_selected_command(
            host,
            ExecCommand(prompt="hello"),
            protocol_client=Mock(spec=ProtocolCommandClient),
        )


@pytest.mark.anyio
async def test_cancelled_exec_closes_agent_session_worker(
    root_turn_adapter,
) -> None:
    started = asyncio.Event()

    async def wait_for_cancellation(*_args, **_kwargs):
        started.set()
        await asyncio.Event().wait()

    root_turn_adapter.side_effect = wait_for_cancellation
    host = SimpleNamespace(
        conversation=SimpleNamespace(
            permissions=preset_permissions("auto"),
        ),
        lifecycle=_lifecycle(),
        history_workspace=".",
    )

    task = asyncio.create_task(
        run_selected_command(
            host,
            ExecCommand(prompt="wait"),
            protocol_client=Mock(spec=ProtocolCommandClient),
        )
    )
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert not [
        item
        for item in asyncio.all_tasks()
        if item is not asyncio.current_task()
        and item.get_name().startswith("agent session ")
        and not item.done()
    ]


def test_upgrade_uses_text_frontend_without_tui_runtime() -> None:
    command = RuntimeUpgradeCommand()

    output_mode = resolve_cli_output_mode(command)
    frontend = resolve_cli_frontend(output_mode)
    design = resolve_cli_design(frontend, output_mode)

    assert output_mode == "text"
    assert isinstance(frontend.application, ConsoleApplicationSink)
    assert isinstance(frontend.runtime, PassiveFrontendRuntime)
    assert design is not None


@pytest.mark.parametrize(
    ("command", "expected"),
    (
        (InteractiveCommand(), "tui"),
        (ResumeCommand(), "tui"),
        (ExecCommand(prompt="inspect"), "text"),
        (ExecCommand(prompt="inspect", output_format="json"), "json"),
        (AgentListenCommand(), "tui"),
        (RuntimeUpgradeCommand(), "text"),
        (SessionArchiveCommand(action="archive", target="session"), "text"),
        (DoctorCommand(), "text"),
        (DoctorCommand(output_format="json"), "json"),
        (McpListCommand(), "text"),
        (McpListCommand(output_format="json"), "json"),
        (McpGetCommand(name="playwright"), "text"),
        (McpGetCommand(name="playwright", output_format="json"), "json"),
        (McpAddCommand(name="playwright"), "text"),
        (McpRemoveCommand(name="playwright"), "text"),
        (McpSetEnabledCommand(name="playwright", enabled=True), "text"),
    ),
)
def test_each_cli_command_resolves_its_output_mode(
    command: CliCommand,
    expected: OutputMode,
) -> None:
    assert resolve_cli_output_mode(command) == expected


@pytest.mark.anyio
@pytest.mark.parametrize(
    "start_error",
    [None, RuntimeError("config service failed")],
    ids=["ready", "start-failed"],
)
async def test_agent_listen_owns_config_service_lifecycle(
    monkeypatch,
    tmp_path,
    start_error,
) -> None:
    tui_runtime = TuiRuntime()
    tui_runtime.open = AsyncMock()
    frontend = SimpleNamespace(
        application=SimpleNamespace(emit=Mock()),
        runtime=tui_runtime,
    )
    controller = SimpleNamespace(
        local_sessions=Mock(),
        frontend=frontend,
        service_runtime=SimpleNamespace(bind=Mock()),
        execution=SimpleNamespace(
            external_mcp=SimpleNamespace(current=None),
            is_service_linked=lambda: False,
        ),
        set_history_workspace=Mock(),
        lifecycle=_lifecycle(),
    )
    preference = SimpleNamespace(load_pref=AsyncMock())
    config_session = SimpleNamespace(workspace=tmp_path)
    config_service = SimpleNamespace(
        start=AsyncMock(side_effect=start_error),
        stop=AsyncMock(),
    )
    config_service_factory = Mock(return_value=config_service)

    monkeypatch.setattr(
        "frontends.cli.bootstrap.ConfigServiceRuntime",
        config_service_factory,
    )
    server_calls = []
    monkeypatch.setattr(
        bootstrap,
        "ServerManage",
        lambda *args, **kwargs: server_calls.append((args, kwargs)) or object(),
    )
    monkeypatch.setattr(bootstrap, "process_env", lambda: {})
    monkeypatch.setattr(bootstrap, "run_selected_command", AsyncMock())
    monkeypatch.setattr(bootstrap, "finalize_application", AsyncMock())
    monkeypatch.setattr(
        "frontends.tui.session.state.preload_tui_prompt_context",
        AsyncMock(),
    )
    confirm_tool_service = AsyncMock(return_value=False)
    monkeypatch.setattr(
        "frontends.tui.features.tool_service.confirm_tui_service_runtime_startup",
        confirm_tool_service,
    )
    report = SimpleNamespace(close=Mock())

    runtime_spec = SimpleNamespace(launch_command=[], working_directory=str(tmp_path))
    operation = bootstrap._run_controller(
        AgentListenCommand(tool_service_profile="api"),
        frontend=frontend,
        design=None,
        animation=SimpleNamespace(),
        preference=preference,
        config_session=config_session,
        report=report,
        runtime_spec=runtime_spec,
        service_context=SimpleNamespace(),
        output_mode="tui",
        permissions=preset_permissions("auto"),
        runtime_services=_runtime_services(),
        application_host_factory=lambda *_args, **_kwargs: controller,
    )

    if start_error is None:
        await operation
    else:
        with pytest.raises(RuntimeError, match="config service failed"):
            await operation

    config_service_factory.assert_called_once_with(
        config_session,
        log_level=const.SHOW_LEVEL,
    )
    config_service.start.assert_awaited_once_with()
    if start_error is None:
        confirm_tool_service.assert_awaited_once_with(controller)
    else:
        confirm_tool_service.assert_not_awaited()
    ((bound_spec,), options), = server_calls
    assert bound_spec is runtime_spec
    assert options == {"env": {}}
    report.close.assert_called_once_with()


@pytest.mark.anyio
async def test_run_controller_closes_report_when_initialization_fails(
    monkeypatch,
    tmp_path,
) -> None:
    report = SimpleNamespace(close=Mock())

    monkeypatch.setattr(
        bootstrap,
        "ServerManage",
        lambda *_args, **_kwargs: object(),
    )
    monkeypatch.setattr(bootstrap, "process_env", lambda: {})

    def fail_controller(*_args, **_kwargs):
        raise RuntimeError("controller failed")

    with pytest.raises(RuntimeError, match="controller failed"):
        await bootstrap._run_controller(
            AgentListenCommand(),
            frontend=SimpleNamespace(),
            design=None,
            animation=SimpleNamespace(),
            preference=SimpleNamespace(),
            config_session=SimpleNamespace(workspace=tmp_path),
            report=report,
            runtime_spec=SimpleNamespace(
                launch_command=[],
                working_directory=str(tmp_path),
            ),
            service_context=SimpleNamespace(),
            output_mode="text",
            permissions=preset_permissions("auto"),
            runtime_services=_runtime_services(),
            application_host_factory=fail_controller,
        )

    report.close.assert_called_once_with()


def test_doctor_json_uses_application_json_sink(monkeypatch) -> None:
    stream = StringIO()
    monkeypatch.setattr(cli_frontend.sys, "stdout", stream)

    frontend = resolve_cli_frontend(
        resolve_cli_output_mode(DoctorCommand(output_format="json"))
    )

    assert isinstance(frontend.application, JsonApplicationSink)


@pytest.mark.parametrize(
    ("stdin_tty", "stdout_tty"),
    ((False, False), (False, True), (True, False)),
)
def test_tui_frontend_requires_interactive_terminal(
    monkeypatch,
    stdin_tty: bool,
    stdout_tty: bool,
) -> None:
    monkeypatch.setattr(
        cli_frontend.sys,
        "stdin",
        SimpleNamespace(isatty=lambda: stdin_tty),
    )
    monkeypatch.setattr(
        cli_frontend.sys,
        "stdout",
        SimpleNamespace(isatty=lambda: stdout_tty),
    )

    with pytest.raises(AppError, match="interactive stdin and stdout"):
        resolve_cli_frontend("tui")


@pytest.mark.anyio
async def test_upgrade_entry_downloads_and_exits_without_opening_runtime(
    monkeypatch,
    tmp_path,
) -> None:
    command = RuntimeUpgradeCommand()
    application_views = []
    upgrade_calls = []
    design = object()
    report = SimpleNamespace(close=Mock(), run_id="test-run")

    class RuntimeStub(object):
        async def open(self) -> None:
            raise AssertionError("upgrade must not open a frontend runtime")

        async def close(self) -> None:
            raise AssertionError("upgrade must not close an unopened runtime")

    frontend = SimpleNamespace(
        application=SimpleNamespace(
            emit=lambda view: application_views.append(view.type),
        ),
        runtime=RuntimeStub(),
    )
    runtime_spec = SimpleNamespace(
        executable=str(tmp_path / "runtime.exe"),
        launch_command=[],
    )
    app_layout = ApplicationLayout(
        mode="source",
        platform="win32",
        executable=tmp_path / "main.py",
        root=tmp_path,
    )

    async def ensure_upgrade(context, **kwargs) -> bool:
        upgrade_calls.append((context, kwargs))
        return True

    monkeypatch.setattr(bootstrap, "observe", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(bootstrap, "RunReport", lambda _path: report)
    monkeypatch.setattr(bootstrap, "resolve_cli_frontend", lambda _mode: frontend)
    monkeypatch.setattr(bootstrap, "resolve_cli_design", lambda _frontend, _mode: design)
    monkeypatch.setattr(bootstrap, "resolve_application_layout", lambda **_kwargs: app_layout)
    monkeypatch.setattr(
        bootstrap,
        "ensure_config_readable",
        lambda: tmp_path / "config.toml",
    )
    monkeypatch.setattr(bootstrap, "ensure_state_home", lambda: tmp_path)
    monkeypatch.setattr(bootstrap, "reports_dir", lambda: tmp_path / "reports")
    monkeypatch.setattr(bootstrap, "Preferences", lambda _path: object())
    monkeypatch.setattr(bootstrap, "resolve_service_runtime", lambda **_kwargs: runtime_spec)
    route = AsyncMock()
    monkeypatch.setattr(bootstrap, "route_shell_tools", route)
    monkeypatch.setattr(bootstrap, "ensure_service_runtime_asset", ensure_upgrade)
    result = await bootstrap._run_application(
        command,
        str(tmp_path / "main.py"),
        SimpleNamespace(),
        (),
        None,
        runtime_services=_runtime_services(),
    )

    assert result == 0
    assert application_views == []
    assert len(upgrade_calls) == 1
    route.assert_not_awaited()
    _context, kwargs = upgrade_calls[0]
    assert kwargs["explicit_upgrade"] is True
    progress = kwargs["progress"]
    assert progress.anim_manager is not None
    assert progress.design is design
    report.close.assert_called_once_with()


@pytest.mark.anyio
@pytest.mark.parametrize("exit_code", (0, 130))
async def test_tui_finalization_prints_summary_after_cleanup(
    exit_code: int,
) -> None:
    events = []
    runtime = TuiRuntime()
    runtime.close = AsyncMock(side_effect=lambda: events.append("runtime"))
    runtime.print_exit_summary = Mock(
        side_effect=lambda *_args, **_kwargs: events.append("summary"),
    )
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=runtime),
        lifecycle=_lifecycle(exit_code),
        resources=SimpleNamespace(
            close=AsyncMock(side_effect=lambda: events.append("resources")),
        ),
        conversation=SimpleNamespace(
            end=AsyncMock(
                side_effect=lambda **_kwargs: events.append("session"),
            ),
            turn_count=1,
            sid="sid_test_1_abcdef",
            take_exit_snapshot=Mock(return_value=SessionExitSnapshot(
                "cid_test_12345678", "sid_test_1_abcdef", "recoverable", None, False,
            )),
        ),
    )

    await bootstrap.finalize_application(
        host,
        output_mode="tui",
        completed=True,
    )

    assert events == ["session", "runtime", "resources", "summary"]
    host.conversation.end.assert_awaited_once_with(reason="exit")
    runtime.print_exit_summary.assert_called_once_with(host.conversation.take_exit_snapshot.return_value)


@pytest.mark.anyio
async def test_tui_finalization_passes_deleted_fact_to_summary_renderer() -> None:
    runtime = TuiRuntime()
    runtime.close = AsyncMock()
    runtime.print_exit_summary = Mock()
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=runtime),
        lifecycle=_lifecycle(),
        resources=SimpleNamespace(close=AsyncMock()),
        conversation=SimpleNamespace(
            end=AsyncMock(),
            turn_count=1,
            sid="sid_test_1_abcdef",
            session_retired=True,
            take_exit_snapshot=Mock(return_value=SessionExitSnapshot(
                "cid_test_12345678", "sid_test_1_abcdef", "deleted", None, True,
            )),
        ),
    )

    await bootstrap.finalize_application(
        host,
        output_mode="tui",
        completed=True,
    )

    runtime.print_exit_summary.assert_called_once_with(host.conversation.take_exit_snapshot.return_value)


@pytest.mark.anyio
async def test_tui_finalization_closes_silently_without_a_conversation() -> None:
    events = []
    runtime = TuiRuntime()
    runtime.close = AsyncMock(side_effect=lambda: events.append("runtime"))
    runtime.print_exit_summary = Mock()
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=runtime),
        lifecycle=_lifecycle(),
        resources=SimpleNamespace(
            close=AsyncMock(side_effect=lambda: events.append("resources")),
        ),
        conversation=SimpleNamespace(
            end=AsyncMock(
                side_effect=lambda **_kwargs: events.append("session"),
            ),
            turn_count=0,
            sid=None,
            take_exit_snapshot=Mock(return_value=None),
        ),
    )

    await bootstrap.finalize_application(
        host,
        output_mode="tui",
        completed=True,
    )

    assert events == ["session", "runtime", "resources"]
    runtime.print_exit_summary.assert_not_called()


@pytest.mark.anyio
async def test_tui_finalization_skips_summary_for_incomplete_session() -> None:
    runtime = TuiRuntime()
    runtime.close = AsyncMock()
    runtime.print_exit_summary = Mock()
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=runtime),
        lifecycle=_lifecycle(),
        conversation=SimpleNamespace(end=AsyncMock(), take_exit_snapshot=Mock(return_value=None)),
        resources=SimpleNamespace(close=AsyncMock()),
    )

    await bootstrap.finalize_application(
        host,
        output_mode="tui",
        completed=False,
    )

    runtime.close.assert_awaited_once_with()
    host.conversation.end.assert_awaited_once_with(reason="error")
    host.resources.close.assert_awaited_once_with()
    runtime.print_exit_summary.assert_not_called()


@pytest.mark.anyio
async def test_tui_finalization_skips_summary_when_cleanup_fails() -> None:
    runtime = TuiRuntime()
    runtime.close = AsyncMock(side_effect=RuntimeError("close failed"))
    runtime.print_exit_summary = Mock()
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=runtime),
        lifecycle=_lifecycle(),
        conversation=SimpleNamespace(end=AsyncMock(), take_exit_snapshot=Mock(return_value=None)),
        resources=SimpleNamespace(close=AsyncMock()),
    )

    with pytest.raises(RuntimeError, match="close failed"):
        await bootstrap.finalize_application(
            host,
            output_mode="tui",
            completed=True,
        )

    host.resources.close.assert_awaited_once_with()
    runtime.print_exit_summary.assert_not_called()


@pytest.mark.anyio
async def test_finalization_closes_resources_when_session_end_fails() -> None:
    runtime = TuiRuntime()
    runtime.close = AsyncMock()
    host = SimpleNamespace(
        frontend=SimpleNamespace(runtime=runtime),
        lifecycle=_lifecycle(1),
        conversation=SimpleNamespace(
            end=AsyncMock(
                side_effect=RuntimeError("session end failed"),
            ),
            take_exit_snapshot=Mock(return_value=None),
        ),
        resources=SimpleNamespace(close=AsyncMock()),
    )

    with pytest.raises(RuntimeError, match="session end failed"):
        await bootstrap.finalize_application(
            host,
            output_mode="text",
            completed=False,
        )

    runtime.close.assert_awaited_once_with()
    host.resources.close.assert_awaited_once_with()
