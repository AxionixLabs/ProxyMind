# -*- coding: utf-8 -*-

import asyncio
import os
from pathlib import Path

import pytest
from prompt_toolkit.document import Document

from agent.adapters.protocol.native_config import NativeRuntime
from agent.adapters.protocol.native_file_search import NativeFileSearch
from frontends.tui.core.input import TuiInputModel


@pytest.fixture
def file_search(repository_root: Path, tmp_path: Path) -> NativeFileSearch:
    pytest.importorskip("agent_runtime")
    binary = NativeRuntime.discover(repository_root, tmp_path).binary
    if binary is None or not binary.is_file():
        pytest.skip("Requires EIDOS_SERVER_BIN")
    return NativeFileSearch(NativeRuntime(binary, tmp_path / "kernel"))


@pytest.fixture
def root(tmp_path: Path) -> Path:
    workspace = tmp_path / "workspace"
    (workspace / ".git" / "objects").mkdir(parents=True)
    return workspace


@pytest.mark.anyio
async def test_search_respects_git_and_ignore_boundaries(file_search: NativeFileSearch, root: Path) -> None:
    (root / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    (root / ".ignore").write_text("excluded/\n", encoding="utf-8")
    visible = {".hidden-target.txt", "visible-target.txt", ".github/target.yml", "src/.gitlab/target"}
    for name in visible | {".git/objects/target", "src/.git/target", "ignored/target", "excluded/target"}:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).touch()
    async with file_search.open(root) as search:
        assert {item.relative for item in await search("target")} == visible
        assert ".gitignore" in {item.relative for item in await search("git")}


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
    async with file_search.open(root) as search:
        assert [item.relative for item in await search("zzx")] == ["src/low-score-more-zzx.txt"]


@pytest.mark.anyio
async def test_search_preserves_literal_path_and_directory_matches(file_search: NativeFileSearch, root: Path) -> None:
    (root / "目录").mkdir()
    names = ("!note", "^note", "'note", "note$")
    for name in (*names, "note"):
        (root / "目录" / name).touch()
    async with file_search.open(root) as search:
        for name in names:
            assert [item.relative for item in await search(name)] == [f"目录/{name}"]
        assert any(item.is_directory and item.relative == "目录" for item in await search("目录"))
        assert {item.relative for item in await search("目录/note")} == {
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
