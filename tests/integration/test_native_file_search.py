# -*- coding: utf-8 -*-

import asyncio
import contextlib
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import (
    AsyncMock,
    patch,
)

import pytest
from prompt_toolkit.document import Document

from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_file_search import NativeFileSearch
from agent.ports.workspace import FileSearchMatch
from frontends.tui.core.input import TuiInputModel
from protocol.eidos.client import EidosConfig
from tests.integration.test_native_kernel import (
    _native_terminal,
    _send_chat_reply,
    requires_desktop_cli,
)
from tests.pty import (
    PtyKey,
    TerminalHarness,
    TerminalSize,
    TerminalSnapshot,
)
from protocol.schema import eidos as api


@pytest.fixture
def file_search(repository_root: Path, tmp_path: Path) -> NativeFileSearch:
    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if binary is None or not binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    return NativeFileSearch(NativeRuntime(binary, tmp_path / "kernel"))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    (workspace / ".git" / "objects").mkdir(parents=True)
    return workspace


@contextlib.asynccontextmanager
async def _snapshots(backend: NativeFileSearch, root: Path):
    updates = asyncio.Queue()

    def publish(text: str, items: tuple[FileSearchMatch, ...]) -> None:
        updates.put_nowait((text, items))

    async with backend.open(root, publish) as submit:
        async def search(text: str, *, minimum: int = 1) -> tuple[FileSearchMatch, ...]:
            async with asyncio.timeout(5):
                await submit(text)
                while True:
                    word, items = await updates.get()
                    assert all(".git" not in Path(item.relative).parts for item in items)
                    if word == text and len(items) >= minimum:
                        return items
        yield search


@pytest.mark.anyio
@pytest.mark.parametrize("cancel_during_walk", [False, True])
async def test_search_owns_one_index_and_ignores_out_of_order_events(
    root: Path, tmp_path: Path, cancel_during_walk: bool,
) -> None:
    queue = asyncio.Queue()
    started = asyncio.Event()
    client = AsyncMock()
    client.next_notification.side_effect = queue.get

    async def request(method, params, *, response_model):
        session = params["sessionId"]
        if method == "fuzzyFileSearch/sessionStart":
            queue.put_nowait(SimpleNamespace(payload=api.FuzzyFileSearchSessionCompletedNotification(sessionId="old")))
            if not cancel_during_walk:
                queue.put_nowait(SimpleNamespace(payload=api.FuzzyFileSearchSessionCompletedNotification(sessionId=session)))
        elif method == "fuzzyFileSearch/sessionUpdate":
            started.set()
            if cancel_during_walk:
                return response_model()
            query = params["query"]
            queue.put_nowait(SimpleNamespace(payload=api.FuzzyFileSearchSessionCompletedNotification(sessionId=session)))
            for identity, word, path in [("old", query, "old"), (session, "old", "stale"), (session, query, query)]:
                queue.put_nowait(SimpleNamespace(payload=api.FuzzyFileSearchSessionUpdatedNotification(
                    sessionId=identity, query=word, files=[{
                        "file_name": path, "root": str(root), "path": path, "match_type": "file", "score": 1,
                    }],
                )))
        return response_model()

    client.request.side_effect = request
    backend = NativeFileSearch(NativeRuntime(Path(sys.executable), tmp_path / "home"))
    with patch("protocol.eidos.client.EidosClient") as create:
        create.return_value.__aenter__.return_value = client
        if cancel_during_walk:
            model = TuiInputModel(workspace_root=root)
            model.file_search.bind(backend)
            model.completion_menu_completions(Document("@a"))
            await asyncio.wait_for(started.wait(), 2)
            await asyncio.wait_for(model.close_file_search(), 2)
        else:
            async with _snapshots(backend, root) as search:
                for query in ("a", "ab", "a"):
                    assert [match.relative for match in await search(query)] == [query]
        assert create.call_args.args[0].request_timeout == EidosConfig().request_timeout
    calls = client.request.await_args_list
    assert len({call.args[1]["sessionId"] for call in calls}) == 1
    assert [call.args[0] for call in calls] == [
        "fuzzyFileSearch/sessionStart",
        *(["fuzzyFileSearch/sessionUpdate"] * (1 if cancel_during_walk else 3)),
        "fuzzyFileSearch/sessionStop",
    ]


@pytest.mark.anyio
async def test_search_timeout_stops_the_session_after_a_stalled_update(root, tmp_path):
    client = AsyncMock()
    client.next_notification.side_effect = asyncio.Queue().get

    async def request(method, params, *, response_model):
        if method == "fuzzyFileSearch/sessionUpdate":
            await asyncio.Future()
        return response_model()

    client.request.side_effect = request
    backend = NativeFileSearch(NativeRuntime(Path(sys.executable), tmp_path / "home"))
    with patch("protocol.eidos.client.EidosClient") as create:
        create.return_value.__aenter__.return_value = client
        async with asyncio.timeout(2), backend.open(root, lambda *_: None) as search:
            with patch("agent.adapters.protocol.native_file_search._SEARCH_TIMEOUT", 0):
                with pytest.raises(TimeoutError):
                    await search("pending")
        assert client.request.await_args.args[0] == "fuzzyFileSearch/sessionStop"


@pytest.mark.anyio
async def test_menu_receives_partial_snapshots_and_replaces_query_during_walk(root, tmp_path):
    notifications = asyncio.Queue()
    queries = asyncio.Queue()
    refreshed = asyncio.Event()
    client = AsyncMock()
    client.next_notification.side_effect = notifications.get

    async def request(method, params, *, response_model):
        if method == "fuzzyFileSearch/sessionUpdate":
            queries.put_nowait((params["sessionId"], params["query"]))
        return response_model()

    def snapshot(query, *names):
        notifications.put_nowait(SimpleNamespace(payload=api.FuzzyFileSearchSessionUpdatedNotification(
            sessionId=session, query=query, files=[
                {"file_name": name, "root": str(root), "path": name, "match_type": "file", "score": 1}
                for name in names
            ],
        )))

    client.request.side_effect = request
    model = TuiInputModel(workspace_root=root)
    model.file_search.bind(NativeFileSearch(NativeRuntime(Path(sys.executable), tmp_path / "home")))
    model.bind_file_search_refresh(refreshed.set)
    with patch("protocol.eidos.client.EidosClient") as create:
        create.return_value.__aenter__.return_value = client
        try:
            async with asyncio.timeout(3):
                assert model.completion_menu_completions(Document("@a")) == ()
                session, query = await queries.get()
                assert query == "a"
                snapshot("a", "abc")
                await refreshed.wait()
                assert model.completion_menu_completions(Document("@a"))[0].display_text == "abc"
                refreshed.clear()
                document = Document("@ab")
                assert model.completion_menu_completions(document) == ()
                assert await queries.get() == (session, "ab")
                snapshot("a", "stale")
                snapshot("ab")
                notifications.put_nowait(SimpleNamespace(
                    payload=api.FuzzyFileSearchSessionCompletedNotification(sessionId=session),
                ))
                # 等到完成通知确实被消费，模拟最后一批结果仍在传输。
                while not notifications.empty():
                    await asyncio.sleep(0)
                assert not refreshed.is_set()
                snapshot("ab", "abd")
                await refreshed.wait()
                assert [entry.display_text for entry in model.completion_menu_completions(document)] == ["abd"]
                refreshed.clear()
                snapshot("ab", "abc", "abd")
                await refreshed.wait()
                assert [entry.display_text for entry in model.completion_menu_completions(document)] == ["abc", "abd"]
                refreshed.clear()
                snapshot("ab")
                while not notifications.empty():
                    await asyncio.sleep(0)
                assert not refreshed.is_set()
                missing = Document("@missing")
                assert model.completion_menu_completions(missing) == ()
                assert await queries.get() == (session, "missing")
                snapshot("missing")
                await refreshed.wait()
                assert model.completion_menu_completions(missing) == ()
        finally:
            await model.close_file_search()
    assert client.request.await_args_list[-1].args[0] == "fuzzyFileSearch/sessionStop"


@pytest.mark.anyio
async def test_search_respects_git_and_ignore_boundaries(file_search: NativeFileSearch, root: Path) -> None:
    (root / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    (root / ".ignore").write_text("excluded/\n", encoding="utf-8")
    visible = {".hidden-target.txt", "visible-target.txt", ".github/target.yml", "src/.gitlab/target"}
    for name in visible | {".git/objects/target", "src/.git/target", "ignored/target", "excluded/target"}:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).touch()
    async with _snapshots(file_search, root) as search:
        assert {item.relative for item in await search("target", minimum=len(visible))} == visible
        assert ".gitignore" in {item.relative for item in await search("git")}
        assert await search("never-present", minimum=0) == ()


@pytest.mark.anyio
@pytest.mark.parametrize("metadata", [".git/objects", "src/nested/.git/objects"])
async def test_search_recovers_when_git_metadata_fills_the_page(
    file_search: NativeFileSearch, root: Path, metadata: str,
) -> None:
    (root / metadata).mkdir(parents=True, exist_ok=True)
    for number in range(90):
        (root / metadata / f"zzx{number}").touch()
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "low-score-more-zzx.txt").touch()
    async with _snapshots(file_search, root) as search:
        assert [item.relative for item in await search("zzx")] == ["src/low-score-more-zzx.txt"]


@pytest.mark.anyio
async def test_search_preserves_literal_path_and_directory_matches(file_search: NativeFileSearch, root: Path) -> None:
    (root / "目录").mkdir()
    names = ("!note", "^note", "'note", "note$")
    for name in (*names, "note"):
        (root / "目录" / name).touch()
    async with _snapshots(file_search, root) as search:
        for name in names:
            assert [item.relative for item in await search(name)] == [f"目录/{name}"]
        assert any(item.is_directory and item.relative == "目录" for item in await search("目录"))
        assert {item.relative for item in await search("目录/note", minimum=len(names) + 1)} == {
            f"目录/{name}" for name in (*names, "note")
        }


@pytest.mark.anyio
async def test_tui_search_uses_current_workspace_and_unicode_offsets(file_search: NativeFileSearch, root: Path) -> None:
    (root / "中文").mkdir()
    name = "🇨🇳-target.txt"
    (root / "中文" / name).touch()
    other = root.parent / "other"
    other.mkdir()
    for number in range(30):
        (other / f"target-{number}.txt").touch()
    model = TuiInputModel(workspace_root=root)
    model.file_search.bind(file_search)
    refreshed = asyncio.Event()
    model.bind_file_search_refresh(refreshed.set)
    document = Document("@target")
    try:
        for text in ("@t", "@ta", "@target"):
            assert model.completion_menu_completions(Document(text)) == ()
        await asyncio.wait_for(refreshed.wait(), 10)
        results = model.completion_menu_completions(document)
        assert results is not None and len(results) == 1
        result = results[0]
        assert result.text == f"中文{os.sep}{name} "
        assert result.display_text == name
        assert model.file_search.match_indices(result.text.strip(), name, "target") == tuple(range(3, 9))
        refreshed.clear()
        model.set_workspace_root(other)
        assert model.completion_menu_completions(document) == ()
        await asyncio.wait_for(refreshed.wait(), 10)
        results = model.completion_menu_completions(document)
        assert results is not None and len(results) == 20
        assert all(item.text.startswith("target-") for item in results)
    finally:
        await model.close_file_search()


def _picker_frame(term: TerminalHarness, query: str, name: str | None) -> TerminalSnapshot:
    """等待光标回到当前草稿，并排除上一查询的只读预览和分段输出的中间帧。"""
    deadline = time.monotonic() + 5
    while True:
        frame = term.screen.snapshot()
        if (
            not frame.cursor.hidden
            and frame.visible_lines[frame.cursor.row].rstrip().endswith(query)
            and (name or "no matches") in frame.visible_text
            and ("enter/tab insert" in frame.visible_text) == (name is not None)
        ):
            return frame
        if time.monotonic() >= deadline:
            pytest.fail(f"Missing picker for {query}, {name}, {frame.cursor}\n{frame.visible_text}")
        time.sleep(0.02)


@requires_desktop_cli
@pytest.mark.pty_acceptance
def test_mention_picker_keeps_selection_across_resize_and_submits_the_project_skill(tmp_path, repository_root):
    workspace = tmp_path / "workspace"
    skill = workspace / ".agents" / "skills" / "webapp-testing"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: webapp-testing\ndescription: 项目专属测试\n---\nPROJECT_SKILL_PROOF\n", encoding="utf-8",
    )
    folder = workspace / "客户端" / "示例页面"
    folder.mkdir(parents=True)
    for number in range(3):
        (folder / f"入口验证-{number}-notes.md").touch()
    calls = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body)
            _send_chat_reply(self, body["model"], {"role": "assistant", "content": "finished-check"})

    with _native_terminal(tmp_path, repository_root, Model, model="local-test", route="chat_completions") as term:
        term.write_user_text("检查 @webapp")
        frame = term.wait_for_screen_text("项目专属测试").visible_text
        assert frame.index("Mentions") < frame.index("› webapp-testing") < frame.index("› 检查 @webapp")
        assert "enter/tab insert · esc close · ↑/↓ select · ←/→ filter" in frame
        term.send_key(PtyKey.TAB)
        term.wait_for_screen_text("检查 $webapp-testing")
        term.resize(TerminalSize(rows=14, columns=48))
        term.write_user_text("@note")
        frame = _picker_frame(term, "@note", "入口验证-2-notes.md").visible_text
        assert "enter/tab insert · esc close · ←/→ filter" in frame
        for width, height, result in (
            (84, 24, "入口验证-2-notes.md"),
            (32, 11, "入口验证-2…"),
            (48, 14, "入口验证-2-notes.md"),
        ):
            term.resize(TerminalSize(rows=height, columns=width))
            term.write_user_text("s")
            term.wait_for_screen_text("› 检查 $webapp-testing @notes")
            populated = _picker_frame(term, "@notes", result)
            term.write_user_text("x")
            empty = _picker_frame(term, "@notesx", None)
            term.send_key(PtyKey.BACKSPACE)
            restored = _picker_frame(term, "@notes", result)
            assert populated.cursor.row == empty.cursor.row == restored.cursor.row
            assert populated.cursor.column == restored.cursor.column == empty.cursor.column - 1
            for screen in (populated, empty, restored):
                assert not screen.cursor.hidden
                hint = screen.visible_lines[screen.cursor.row - 2]
                assert "esc close" in hint
                assert ("enter/tab insert" in hint) == (screen is not empty)
            term.send_key(PtyKey.BACKSPACE)
            _picker_frame(term, "@note", result)
        term.write_user_text("\x1b[B")
        term.wait_for_screen_text("› 入口验证-1-notes.md")
        term.resize(TerminalSize(rows=11, columns=32))
        frame = term.wait_for_screen_text("› 入口验证-1…").visible_text
        assert "入口验证-0…" in frame and "入口验证-2…" in frame
        assert "All Results" in frame and "Mentions" not in frame
        term.resize(TerminalSize(rows=22, columns=96))
        frame = term.wait_for_screen_text("↑/↓ select").visible_text
        assert "› 入口验证-1-notes.md" in frame
        term.send_key(PtyKey.TAB)
        prompt = f"检查 $webapp-testing {folder.relative_to(workspace) / '入口验证-1-notes.md'}"
        assert "Mentions" not in term.wait_for_screen_text(prompt).visible_text
        term.send_key(PtyKey.ENTER)
        final = term.wait_for_screen_text("finished-check", timeout=20).visible_text
        assert "Under-development features enabled" not in final and "Mentions" not in final
    assert len(calls) == 1
    messages = json.dumps(calls[0]["messages"], ensure_ascii=False)
    assert "PROJECT_SKILL_PROOF" in messages
    assert any(message.get("content") == prompt for message in calls[0]["messages"])


@requires_desktop_cli
@pytest.mark.pty_acceptance
def test_mention_picker_consumes_confirmation_until_current_matches_arrive(tmp_path, repository_root):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    for number in range(2):
        (workspace / f"quick-file-{number}.txt").touch()
    calls = []

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body["messages"])
            _send_chat_reply(self, body["model"], {"role": "assistant", "content": "sent-ok"})

    with _native_terminal(tmp_path, repository_root, Model, model="local-test", route="chat_completions") as term:
        term.write_user_text("看 @qui")
        term.wait_for_screen_text("› quick-file-0.txt")
        for key, query in (("c\t", "quic"), ("k\r", "quick")):
            term.write_user_text(key)
            term.wait_for_screen_text(f"› 看 @{query}")
            term.wait_for_screen_text("› quick-file-0.txt")
        term.resize(TerminalSize(rows=7, columns=20))
        first = term.wait_for_screen_text("1/2")
        term.write_user_text("\x1b[B")
        second = term.wait_for_screen_text("2/2")
        assert first.cursor == second.cursor
        term.resize(TerminalSize(rows=18, columns=88))
        term.wait_for_screen_text("› quick-file-1.txt")
        term.write_user_text("z")
        empty = term.wait_for_screen_text("no matches")
        assert "insert" not in empty.visible_text
        term.write_user_text("\t\r!")
        term.wait_for_screen_text("› 看 @quickz!")
        assert not calls
        term.send_key(PtyKey.BACKSPACE)
        term.wait_for_screen_text("no matches")
        term.send_key(PtyKey.ESCAPE)
        term.wait_for_screen_text("local-test")
        term.send_key(PtyKey.ENTER)
        term.wait_for_screen_text("sent-ok", timeout=20)
    assert len(calls) == 1
    assert any(message.get("content") == "看 @quickz" for message in calls[0])
