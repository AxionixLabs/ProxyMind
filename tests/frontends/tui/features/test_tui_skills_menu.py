# -*- coding: utf-8 -*-

import asyncio
import contextlib
import typing
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    call,
    patch,
)

import pytest
from prompt_toolkit.document import Document
from prompt_toolkit.input.defaults import create_pipe_input
from prompt_toolkit.keys import Keys
from prompt_toolkit.output import DummyOutput

from agent.application.config.skills import SkillSpec
from agent.ports.workspace import (
    FileSearchMatch,
    FileSearchQuery,
    FileSearchUpdate,
)
from frontends.tui.core.input import TuiInputModel
from frontends.tui.core.menu import (
    TUI_MENU_STYLE,
    TuiMenu,
)
from frontends.tui.core.models import (
    MenuEmptyAcceptAction,
    MenuFooterHint,
)
from frontends.tui.core.runtime import TuiRuntime
from frontends.tui.features import skills as skills_feature
from frontends.tui.prompting import files as file_search_module
from frontends.tui.prompting.files import FileSearchManager
from frontends.tui.prompting.skills import (
    SkillTokenLexer,
    skill_match_score,
)
from frontends.tui.rendering.fragments import fragments_text
from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore


class _FileSearchBackend:
    """通过异步查询控制结果到达时机，记录每个弹窗的连接生命周期。"""

    def __init__(self, *matches: FileSearchMatch) -> None:
        self.connect = AsyncMock()
        self.query = AsyncMock(return_value=matches)
        self.roots: list[Path] = []
        self.closed: list[Path] = []

    @contextlib.asynccontextmanager
    async def open(self, root: Path, publish: FileSearchUpdate) -> typing.AsyncIterator[FileSearchQuery]:
        """在上下文退出时登记已释放的工作区。"""
        self.roots.append(root)
        await self.connect(root)
        async def update(text: str) -> None:
            publish(text, await self.query(text))

        try:
            yield update
        finally:
            self.closed.append(root)


def _skill(tmp_path: Path, name: str = "APP QA") -> SkillSpec:
    """构造菜单测试使用的 skill。"""
    return SkillSpec(
        name=name,
        description="通过截图测试灯具业务。",
        source="project",
        root=tmp_path / name,
        entry=tmp_path / name / "SKILL.md",
    )


async def _wait_for_file_completions(
    runtime: TuiRuntime,
    document: Document,
    *,
    minimum: int = 1,
) -> tuple:
    """等待指定 `@` 查询的后台文件快照。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 2.0
    while loop.time() < deadline:
        completions = runtime.input_model.completion_menu_completions(document)
        if completions is not None and len(completions) >= minimum:
            return completions
        await asyncio.sleep(0.01)
    raise AssertionError("file completions did not become available")


@pytest.mark.anyio
async def test_skills_root_opens_list_in_main_input(
    tmp_path: Path,
) -> None:
    skill = _skill(tmp_path)

    runtime = TuiRuntime()
    runtime.input_model.set_skills((skill,))
    runtime.select_menu = AsyncMock(return_value="list")
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))

    assert await skills_feature.choose_skill(runtime, session, (skill,)) is None

    root_request = runtime.select_menu.await_args.args[0]
    assert root_request.title_accent_suffix == ""
    assert root_request.status == "Browse and manage available skills."
    assert root_request.help_text == ""
    assert [option.label for option in root_request.options] == [
        "List skills",
        "Enable/Disable Skills",
    ]
    assert root_request.options[0].detail == (
        "Tip: press @ to open this list directly."
    )
    assert runtime.screen.input.buffer.text == "@"
    assert runtime.screen.input.buffer.cursor_position == 1


@pytest.mark.anyio
async def test_skill_list_escape_drops_only_the_generated_prefix(tmp_path: Path) -> None:
    with create_pipe_input() as pipe:
        runtime = TuiRuntime(input_obj=pipe, output_obj=DummyOutput())
        runtime.input_model.set_skills((_skill(tmp_path, "browser"),))
        await runtime.open()
        try:
            buffer = runtime.screen.input.buffer
            for from_menu, query, expected in (
                (False, "@", "@"),
                (True, "", ""),
                (True, "bro", "@bro"),
                (True, "", ""),
            ):
                buffer.reset()
                if from_menu:
                    runtime.open_skill_search()
                pipe.send_text(query + "\x1b")
                async with asyncio.timeout(2):
                    while buffer.text != expected or buffer.complete_state is not None:
                        await asyncio.sleep(0.01)
                assert runtime.input_model.completion_menu_completions(buffer.document) is None
            pipe.send_text("/model\r")
            async with asyncio.timeout(2):
                while buffer.text != "/model ":
                    await asyncio.sleep(0.01)
            assert runtime.submissions.message_queue.empty()
        finally:
            await runtime.close()


@pytest.mark.anyio
async def test_manage_skills_toggles_persist_and_refresh_input_snapshot(
    tmp_path: Path,
) -> None:
    skill = _skill(tmp_path)

    store = ConfigStore(tmp_path / "config.toml")
    session = ConfigSession(store)
    runtime = TuiRuntime()
    runtime.input_model.set_skills((skill,))
    task = asyncio.create_task(skills_feature.choose_skill(runtime, session, (skill,)))
    await asyncio.sleep(0)
    menu = runtime.screen.menu
    menu._choose_index(1)
    assert menu.handle_paste("APP")
    assert menu.state.query == "APP"
    manage_request = menu.state.request
    assert manage_request.title == "Enable/Disable Skills"
    assert manage_request.help_text.startswith("Turn skills on or off")
    assert isinstance(manage_request.footer_hint, MenuFooterHint)
    assert tuple(
        command.description
        for command in manage_request.footer_hint.commands
    ) == ("to toggle", "to go back")
    assert manage_request.search_help_text == "Type to search skills"
    assert manage_request.search_prompt_prefix == "> "
    assert manage_request.search_prompt_style == (
        "class:tui-menu.search.placeholder"
    )
    assert manage_request.search_query_style == ""
    assert manage_request.search_empty_text == "no matches"
    assert manage_request.empty_accept_action is MenuEmptyAcceptAction.IGNORE
    assert not manage_request.separate_options
    assert manage_request.options[0].label == "[x] APP QA"
    assert manage_request.options[0].detail == "通过截图测试灯具业务。"

    manage_request.options[0].on_select()

    assert store.read_raw()["skills"]["disabled"] == ["APP QA"]
    assert runtime.input_model.skills == ()

    manage_request.options[0].on_select()

    assert store.read_raw()["skills"]["disabled"] == []
    assert runtime.input_model.skills == (skill,)
    assert menu.state.query == "APP"
    menu.cancel()
    assert menu.active_view_id() == "skills:root"
    assert menu.selected_index() == 1
    menu.cancel()
    await task


@pytest.mark.anyio
async def test_reenable_only_selected_skill_preserves_allowlist(tmp_path):
    session = ConfigSession(ConfigStore(tmp_path / "config.toml"))
    session.update_user({("skills", "enabled"): ["first"]})
    runtime = TuiRuntime()
    first = _skill(tmp_path, "first")
    task = asyncio.create_task(skills_feature.choose_skill(runtime, session, (first, _skill(tmp_path, "second"))))
    await asyncio.sleep(0)
    menu = runtime.screen.menu
    menu._choose_index(1)
    option = menu.state.request.options[0]
    option.on_select()
    assert runtime.input_model.skills == ()
    option.on_select()
    assert runtime.input_model.skills == (first,)
    assert session.load()["skills"]["enabled"] == ["first"]
    menu.cancel()
    assert menu.active_view_id() == "skills:root"
    menu.cancel()
    await task


@pytest.mark.anyio
async def test_manage_skills_uses_compact_search_layout_and_empty_state(
    tmp_path: Path,
) -> None:
    skill = _skill(tmp_path, "Browser")
    request = skills_feature._manage_request(
        (skill,),
        {"browser": True},
        lambda _skill: None,
    )
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 80,
    )
    task = asyncio.create_task(menu.request(request))
    await asyncio.sleep(0)

    assert fragments_text(menu.fragments()) == "\n".join((
        "  Enable/Disable Skills",
        "  Turn skills on or off. Your changes are saved automatically.",
        "  ",
        "  Type to search skills",
        "  > ",
        "\u203a [x] Browser  通过截图测试灯具业务。",
        "  ",
        "  Press space or enter to toggle; esc to go back",
    ))

    menu._update_query("q")
    fragments = menu.fragments()
    assert fragments_text(fragments) == "\n".join((
        "  Enable/Disable Skills",
        "  Turn skills on or off. Your changes are saved automatically.",
        "  ",
        "  Type to search skills",
        "  > q",
        "  no matches",
        "  ",
        "  Press space or enter to toggle; esc to go back",
    ))
    assert ("class:tui-menu.search.placeholder", "> ") in fragments
    assert ("class:tui-menu.search", "q") in fragments
    assert (
        "class:tui-menu.search.empty",
        "  no matches",
    ) in fragments
    enter = next(
        binding.handler
        for binding in menu.key_bindings.bindings
        if binding.keys == (Keys.Enter,)
    )
    enter(None)
    assert not task.done()

    help_style = TUI_MENU_STYLE.get_attrs_for_style_str(
        "class:tui-menu.search.placeholder"
    )
    empty_style = TUI_MENU_STYLE.get_attrs_for_style_str(
        "class:tui-menu.search.empty"
    )
    assert help_style.color == empty_style.color
    assert help_style.dim
    assert empty_style.dim
    assert empty_style.italic

    menu.cancel()
    assert await task is None


@pytest.mark.anyio
async def test_manage_skills_search_filters_and_orders_by_name_score(
    tmp_path: Path,
) -> None:
    skills = (
        SkillSpec(
            name="a-b-c",
            description="First description",
            source="project",
            root=tmp_path / "a-b-c",
            entry=tmp_path / "a-b-c" / "SKILL.md",
        ),
        SkillSpec(
            name="abacus",
            description="Second description",
            source="project",
            root=tmp_path / "abacus",
            entry=tmp_path / "abacus" / "SKILL.md",
        ),
        SkillSpec(
            name="myabc",
            description="abc only appears in the description",
            source="project",
            root=tmp_path / "myabc",
            entry=tmp_path / "myabc" / "SKILL.md",
        ),
        SkillSpec(
            name="Browser",
            description="description-only-needle",
            source="project",
            root=tmp_path / "Browser",
            entry=tmp_path / "Browser" / "SKILL.md",
        ),
        SkillSpec(
            name="xray",
            description="Lowercase tie",
            source="project",
            root=tmp_path / "xray",
            entry=tmp_path / "xray" / "SKILL.md",
        ),
        SkillSpec(
            name="Xylophone",
            description="Uppercase tie",
            source="project",
            root=tmp_path / "Xylophone",
            entry=tmp_path / "Xylophone" / "SKILL.md",
        ),
    )
    request = skills_feature._manage_request(
        skills,
        {skill.name.casefold(): True for skill in skills},
        lambda _skill: None,
    )
    menu = TuiMenu(
        invalidate=lambda: None,
        focus_menu=lambda: None,
        focus_input=lambda: None,
        get_width=lambda: 100,
    )
    task = asyncio.create_task(menu.request(request))
    await asyncio.sleep(0)

    menu._update_query(" abc ")
    assert menu.state is not None
    _start, matches = menu._visible_options(menu.state)
    assert [option.value.name for option in matches] == [
        "abacus",
        "a-b-c",
        "myabc",
    ]

    menu._update_query("description-only-needle")
    _start, matches = menu._visible_options(menu.state)
    assert matches == ()

    menu._update_query("x")
    _start, matches = menu._visible_options(menu.state)
    assert [option.value.name for option in matches] == [
        "Xylophone",
        "xray",
    ]

    menu.cancel()
    assert await task is None


@pytest.mark.parametrize(
    ("name", "query", "expected"),
    (
        ("abc", "abc", -100),
        ("a-b-c", "abc", -98),
        ("myabc", "abc", 0),
        ("FooBar", "foO", -100),
        ("İstanbul", "is", -99),
        ("ΟΣ", "οσ", -100),
        ("straße", "strasse", None),
    ),
)
def test_skill_match_score_uses_expected_fuzzy_scoring(
    name: str,
    query: str,
    expected: int | None,
) -> None:
    assert skill_match_score(name, query) == expected


def test_at_query_keeps_the_default_input_style() -> None:
    lexer = SkillTokenLexer(skills=lambda: ())
    get_line = lexer.lex_document(Document("@"))
    assert get_line(0) == [("", "@")]

    style = TuiRuntime().screen.application.style
    attrs = style.get_attrs_for_style_str("class:skill-token")
    assert attrs.color == "ansicyan"
    assert attrs.bgcolor == ""
    assert not attrs.dim


@pytest.mark.anyio
async def test_at_query_cursor_stays_after_sigil_and_backspace_removes_it(
    tmp_path: Path,
) -> None:
    skill = _skill(tmp_path, "Browser")
    with create_pipe_input() as input_obj:
        runtime = TuiRuntime(input_obj=input_obj, output_obj=DummyOutput())
        runtime.input_model.set_skills((skill,))

        await runtime.open()
        try:
            input_obj.send_text("@")
            await asyncio.sleep(0.05)
            buffer = runtime.screen.input.buffer
            assert buffer.text == "@"
            assert buffer.cursor_position == 1
            assert buffer.complete_state is not None

            input_obj.send_text("\x7f")
            for _ in range(100):
                if buffer.text == "":
                    break
                await asyncio.sleep(0.001)
            assert buffer.text == ""
            assert buffer.cursor_position == 0
        finally:
            await runtime.close()


@pytest.mark.anyio
async def test_at_popup_left_and_right_switch_search_mode_tabs(
    tmp_path: Path,
) -> None:
    skill = _skill(tmp_path, "Browser")
    with create_pipe_input() as input_obj:
        runtime = TuiRuntime(input_obj=input_obj, output_obj=DummyOutput())
        runtime.input_model.set_skills((skill,))

        await runtime.open()
        try:
            input_obj.send_text("@")
            for _ in range(100):
                if runtime.screen.input.buffer.complete_state is not None:
                    break
                await asyncio.sleep(0.001)
            assert runtime.screen.input.buffer.cursor_position == 1
            assert runtime.input_model.skill_search_mode == "All Results"
            header = runtime.screen._mention_header_fragments()
            assert any("tab-selected" in style and text.strip() == "All Results" for style, text in header)
            assert "Filesystem Only" in fragments_text(header)
            assert fragments_text(runtime.screen._completion_hint_fragments()).strip() == (
                "enter/tab insert · esc close · ↑/↓ select · ←/→ filter"
            )

            input_obj.send_text("\x1b[C")
            await asyncio.sleep(0.02)
            assert runtime.input_model.skill_search_mode == "Filesystem Only"
            assert runtime.screen.input.buffer.cursor_position == 1
            assert any(
                "tab-selected" in style and text.strip() == "Filesystem Only"
                for style, text in runtime.screen._mention_header_fragments()
            )

            input_obj.send_text("\x1b[D")
            await asyncio.sleep(0.02)
            assert runtime.input_model.skill_search_mode == "All Results"
            assert runtime.screen.input.buffer.cursor_position == 1
        finally:
            await runtime.close()


@pytest.mark.anyio
async def test_at_popup_reopen_resets_mode_and_restarts_identical_search(
    tmp_path: Path,
) -> None:
    """验证相同 `@` 查询在新 popup 中不会继承旧搜索会话。"""
    backend = _FileSearchBackend(FileSearchMatch("foo.txt", False))
    runtime = TuiRuntime(TuiInputModel(workspace_root=tmp_path))
    runtime.input_model.file_search.bind(backend)
    buffer = runtime.screen.input.buffer
    text = "@foo @foo"
    try:
        buffer.document = Document(text, cursor_position=len("@foo"))
        runtime.input_model.refresh_completion_menu(buffer)
        await _wait_for_file_completions(runtime, buffer.document)

        runtime.input_model._skill_search_mode_index = 2
        runtime.input_model.dismiss_completion_menu(buffer)
        buffer.cursor_position = len(text)
        runtime.input_model.sync_completion_menu(buffer)

        assert runtime.input_model.skill_search_mode == "All Results"
        await _wait_for_file_completions(runtime, buffer.document)
        assert backend.query.await_args_list == [call("foo"), call("foo")]
        assert backend.roots == [tmp_path.resolve()] * 2
    finally:
        await runtime.input_model.close_file_search()
    assert backend.closed == backend.roots


@pytest.mark.anyio
async def test_at_plugins_mode_query_finishes_loading(tmp_path: Path) -> None:
    """验证切到 Plugins 后继续输入时文件搜索等待状态仍会收敛。"""
    runtime = TuiRuntime(TuiInputModel(workspace_root=tmp_path))
    runtime.input_model.file_search.bind(_FileSearchBackend())
    buffer = runtime.screen.input.buffer
    try:
        buffer.document = Document("@")
        runtime.input_model.refresh_completion_menu(buffer)
        runtime.input_model.cycle_skill_search_mode(1)
        runtime.input_model.cycle_skill_search_mode(1)
        assert runtime.input_model.skill_search_mode == "Plugins"

        buffer.insert_text("missing-plugin")
        deadline = asyncio.get_running_loop().time() + 2.0
        while runtime.input_model.completion_empty_message(buffer.document) == "loading...":
            if asyncio.get_running_loop().time() >= deadline:
                raise AssertionError("plugin-mode file search did not complete")
            await asyncio.sleep(0.01)

        assert runtime.input_model.skill_search_mode == "Plugins"
        assert runtime.input_model.completion_empty_message(buffer.document) == "no matches"
    finally:
        await runtime.input_model.close_file_search()


def test_at_sigiled_skill_alias_switches_to_dollar_sigil(
    tmp_path: Path,
) -> None:
    skill = _skill(tmp_path, "review")
    runtime = TuiRuntime()
    runtime.input_model.set_skills((skill,))

    completions = runtime.input_model.completion_menu_completions(
        Document("@rev")
    )

    assert completions is not None
    assert [completion.text for completion in completions] == ["$review "]


@pytest.mark.anyio
async def test_at_filesystem_search_filters_and_inserts_paths(tmp_path: Path) -> None:
    """验证文件和目录使用查询返回的顺序、类型与高亮位置。"""
    backend = _FileSearchBackend(
        FileSearchMatch("AGENTS.md", False, (0,)),
        FileSearchMatch("app", True, (0,)),
    )
    runtime = TuiRuntime(TuiInputModel(workspace_root=tmp_path))
    runtime.input_model.file_search.bind(backend)
    buffer = runtime.screen.input.buffer
    try:
        buffer.document = Document("@a")
        runtime.input_model.refresh_completion_menu(buffer)
        completions = await _wait_for_file_completions(runtime, buffer.document, minimum=2)
        runtime.input_model.refresh_completion_menu(buffer)
        snapshot = runtime.input_model.token_menu_snapshot(buffer)
        assert snapshot is not None
        assert [item.kind for item in snapshot.items] == ["file-mention", "directory-mention"]
        assert snapshot.items[0].match_indices == (0,)
        assert [item.meta_text for item in snapshot.items] == ["./  File", "./  Dir"]

        buffer.document = Document("@ap")
        runtime.input_model.sync_completion_menu(buffer)
        preview = runtime.input_model.token_menu_snapshot(buffer)
        assert preview is not None and not preview.selectable
        assert [item.display_text for item in preview.items] == ["AGENTS.md", "app"]
        assert buffer.complete_state is None
        assert runtime.input_model._selected_menu_completion(buffer) is None
        await _wait_for_file_completions(runtime, buffer.document, minimum=2)
        buffer.document = Document("@a")
        await _wait_for_file_completions(runtime, buffer.document, minimum=2)
        runtime.input_model.refresh_completion_menu(buffer)
        runtime.input_model.cycle_skill_search_mode(1)
        runtime.input_model._apply_menu_completion(buffer, completions[1])
        assert buffer.text == "app "

        backend.query.return_value = ()
        buffer.document = Document("@zzz")
        runtime.input_model.refresh_completion_menu(buffer)
        async with asyncio.timeout(2):
            while runtime.input_model.completion_empty_message(buffer.document) != "no matches":
                await asyncio.sleep(0.01)
        assert runtime.screen._completion_fallback_fragments() == [
            ("class:completion-menu.empty.mention", "  no matches"),
        ]
        empty_style = runtime.input_model.style.get_attrs_for_style_str("class:completion-menu.empty.mention")
        assert empty_style.italic and not empty_style.dim
    finally:
        await runtime.input_model.close_file_search()


@pytest.mark.anyio
async def test_at_tab_applies_unicode_file_and_highlights_only_filename(tmp_path: Path) -> None:
    relative = "src/👩‍💻target.txt"
    start = relative.index("tar")
    backend = _FileSearchBackend(FileSearchMatch(relative, False, (start, start + 1, start + 2)))
    with create_pipe_input() as pipe:
        runtime = TuiRuntime(TuiInputModel(workspace_root=tmp_path), input_obj=pipe, output_obj=DummyOutput())
        runtime.input_model.file_search.bind(backend)
        await runtime.open()
        try:
            buffer = runtime.screen.input.buffer
            pipe.send_text("@tar")
            async with asyncio.timeout(2):
                while buffer.text != "@tar" or buffer.complete_state is None:
                    await asyncio.sleep(0.01)
            snapshot = runtime.input_model.token_menu_snapshot(buffer)
            assert snapshot is not None
            assert snapshot.items[0].match_indices == (3, 4, 5)
            pipe.send_text("\t")
            async with asyncio.timeout(2):
                while buffer.text != f"{Path(relative)} ":
                    await asyncio.sleep(0.01)
        finally:
            await runtime.close()
    assert backend.closed == backend.roots


@pytest.mark.anyio
async def test_at_file_search_remains_responsive_and_closes_pending_query(tmp_path: Path) -> None:
    entered = asyncio.Event()
    stopped = asyncio.Event()

    async def blocked(text: str) -> tuple[FileSearchMatch, ...]:
        entered.set()
        try:
            await asyncio.Event().wait()
            return ()
        finally:
            stopped.set()

    backend = _FileSearchBackend()
    backend.query.side_effect = blocked
    search = FileSearchManager()
    search.bind(backend)
    try:
        assert search.completions("@a", workspace_root=tmp_path) == ()
        await asyncio.wait_for(entered.wait(), 2)
        assert search.empty_message("@a") == "loading..."
        assert search.completions("@a", workspace_root=tmp_path) == ()
        backend.query.assert_awaited_once_with("a")
    finally:
        await asyncio.wait_for(search.close(), 2)
    assert stopped.is_set()
    assert backend.closed == [tmp_path.resolve()]


@pytest.mark.anyio
@pytest.mark.parametrize("switch_workspace", [False, True])
async def test_at_file_search_retires_connection_still_opening(
    tmp_path: Path, switch_workspace: bool,
) -> None:
    """菜单关闭或切换工作区后，旧连接即使启动成功也只能退出。"""
    entered = asyncio.Event()
    release = asyncio.Event()
    refreshed = asyncio.Event()
    old = tmp_path / "old"
    new = tmp_path / "new"

    async def connect(root: Path) -> None:
        if root == old:
            entered.set()
            await release.wait()

    backend = _FileSearchBackend(FileSearchMatch("target.txt", False))
    backend.connect.side_effect = connect
    search = FileSearchManager()
    search.bind(backend)
    search.bind_refresh(refreshed.set)
    try:
        assert search.completions("@target", workspace_root=old) == ()
        await asyncio.wait_for(entered.wait(), 2)
        if switch_workspace:
            assert search.completions("@target", workspace_root=new) == ()
            await asyncio.wait_for(refreshed.wait(), 2)
            refreshed.clear()
            release.set()
            async with asyncio.timeout(2):
                while old not in backend.closed:
                    await asyncio.sleep(0)
            assert search.completions("@target", workspace_root=new)[0].text == "target.txt "
            backend.query.assert_awaited_once_with("target")
        else:
            search.cancel()
            closing = asyncio.create_task(search.close())
            await asyncio.sleep(0)
            assert not closing.done()
            release.set()
            await asyncio.wait_for(closing, 2)
            backend.query.assert_not_awaited()
        assert not refreshed.is_set()
    finally:
        release.set()
        await search.close()
    assert backend.closed == backend.roots


@pytest.mark.anyio
@pytest.mark.parametrize("stale_failure", [False, True])
async def test_at_file_search_rejects_stale_query_results(tmp_path: Path, stale_failure: bool) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    latest_started = asyncio.Event()
    latest = asyncio.Event()
    refreshed = asyncio.Event()

    async def query(text: str) -> tuple[FileSearchMatch, ...]:
        if text == "alpha":
            started.set()
            await release.wait()
            if stale_failure:
                raise RuntimeError("obsolete query failed")
        elif text == "beta":
            latest_started.set()
            await latest.wait()
        return (FileSearchMatch(f"{text}.txt", False),)

    backend = _FileSearchBackend()
    backend.query.side_effect = query
    search = FileSearchManager()
    search.bind(backend)
    search.bind_refresh(refreshed.set)
    try:
        assert search.completions("@first", workspace_root=tmp_path) == ()
        await asyncio.wait_for(refreshed.wait(), 2)
        assert search.completions("@first", workspace_root=tmp_path)[0].text == "first.txt "
        refreshed.clear()
        assert search.completions("@alpha", workspace_root=tmp_path) == ()
        await asyncio.wait_for(started.wait(), 2)
        assert search.completions("@beta", workspace_root=tmp_path) == ()
        release.set()
        await asyncio.wait_for(latest_started.wait(), 2)
        assert search.completions("@beta", workspace_root=tmp_path) == ()
        assert search.empty_message("@beta") == "loading..."
        refreshed.clear()
        latest.set()
        await asyncio.wait_for(refreshed.wait(), 2)
        assert [item.text for item in search.completions("@beta", workspace_root=tmp_path)] == ["beta.txt "]
        assert backend.query.await_args_list == [call("first"), call("alpha"), call("beta")]
        if not stale_failure:
            assert backend.roots == [tmp_path.resolve()]
    finally:
        await search.close()
    assert backend.closed == backend.roots


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["open", "query"])
async def test_at_file_search_failure_settles_and_retries_only_after_new_input(
    tmp_path: Path, failure: str,
) -> None:
    backend = _FileSearchBackend(FileSearchMatch("ok.txt", False))
    error = RuntimeError("file search unavailable")
    failed_operation = backend.connect if failure == "open" else backend.query
    failed_operation.side_effect = error
    refreshed = asyncio.Event()
    search = FileSearchManager()
    search.bind(backend)
    search.bind_refresh(refreshed.set)
    try:
        with patch.object(file_search_module, "observe_exception") as observe:
            assert search.completions("@broken", workspace_root=tmp_path) == ()
            await asyncio.wait_for(refreshed.wait(), 2)
            assert search.completions("@broken", workspace_root=tmp_path) == ()
            assert search.empty_message("@broken") == "no matches"
            observe.assert_called_once_with("file_search.failed", error, level="WARNING")
        assert backend.roots == [tmp_path.resolve()]
        failed_operation.side_effect = None
        refreshed.clear()
        assert search.completions("@ok", workspace_root=tmp_path) == ()
        await asyncio.wait_for(refreshed.wait(), 2)
        assert search.completions("@ok", workspace_root=tmp_path)[0].text == "ok.txt "
    finally:
        await search.close()


def test_at_plugin_uses_brand_and_cyan_selection_styles(
    tmp_path: Path,
) -> None:
    """验证 `@` Plugin 普通态为品牌亮青色、选中态与 Skill 共用青色。"""
    plugin = SkillSpec(
        name="Visualize",
        description="Plugin description",
        source="plugin",
        root=tmp_path / "plugin",
        entry=tmp_path / "plugin" / "SKILL.md",
    )
    skill = _skill(tmp_path, "APP QA")
    runtime = TuiRuntime(TuiInputModel(workspace_root=tmp_path))
    runtime.input_model.set_skills((plugin, skill))
    buffer = runtime.screen.input.buffer
    buffer.document = Document("@")
    runtime.input_model.refresh_completion_menu(buffer)

    snapshot = runtime.input_model.token_menu_snapshot(buffer)
    assert snapshot is not None
    plugin_index = next(
        index
        for index, item in enumerate(snapshot.items)
        if item.kind == "plugin-mention"
    )
    plugin_style = runtime.screen.application.style.get_attrs_for_style_str(
        "class:token-menu.plugin-mention"
    )
    plugin_current = runtime.screen.application.style.get_attrs_for_style_str(
        "class:token-menu.plugin-mention.current"
    )
    skill_current = runtime.screen.application.style.get_attrs_for_style_str(
        "class:token-menu.skill-mention.current"
    )

    assert plugin_style.color == "ansibrightcyan"
    assert plugin_style.bold is False
    assert plugin_current.color == "ansicyan"
    assert plugin_current.bold
    assert plugin_current == skill_current
    assert plugin_index >= 0
