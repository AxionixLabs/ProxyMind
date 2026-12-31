import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler

import pytest

from tests.external_mcp.fixtures import (
    FixtureSpec,
    read_facts,
)
from tests.integration.test_native_kernel import (
    _native_terminal,
    _send_chat_reply,
    requires_desktop_cli,
)
from tests.pty import (
    PtyKey,
    TerminalSize,
)

pytestmark = [requires_desktop_cli, pytest.mark.pty_acceptance]


def _model(name, arguments, ready, release, replies):
    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not ready.is_set():
                ready.set()
                assert release.wait(timeout=20)
                response = {"role": "assistant", "tool_calls": [{
                    "index": 0, "id": "call_1", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
                }]}
            else:
                replies.extend(msg["content"] for msg in body["messages"] if msg["role"] == "tool")
                response = {"role": "assistant", "content": "interaction-done"}
            _send_chat_reply(self, body["model"], response)

    return Model


def _start(term, ready, release):
    term.write_user_text("begin")
    term.send_key(PtyKey.ENTER)
    try:
        assert ready.wait(timeout=20)
        term.write_user_text("保留草稿")
        term.wait_for_screen_text("保留草稿")
    finally:
        release.set()


def _visible(term, *fragments):
    deadline = time.monotonic() + 15
    while True:
        current = term.screen.snapshot().visible_text
        if all(part in current for part in fragments):
            return current
        if time.monotonic() > deadline:
            pytest.fail(f"Expected visible text {fragments!r} in\n{current}")
        time.sleep(0.02)


def _finish(term, *, interrupted=False):
    screen = _visible(term, "Conversation interrupted" if interrupted else "interaction-done", "› 保留草稿")
    assert "› 保留草稿" in (line.rstrip() for line in screen.splitlines())
    assert "Question " not in screen and "Field 1/1" not in screen
    for _ in "保留草稿":
        term.send_key(PtyKey.BACKSPACE)


@pytest.mark.parametrize(("width", "height", "cancel"), [(100, 26, False), (52, 16, False), (44, 14, True)])
def test_native_questions_navigate_notes_and_partial_submission(tmp_path, repository_root, width, height, cancel):
    ready, release, replies = threading.Event(), threading.Event(), []
    questions = [{
        "id": "target", "header": "环境", "question": "需要将当前版本发布到哪个环境，是否需要先在内部验证？",
        "options": [
            {"label": "正式", "description": "直接上线，所有用户均可访问并收到更新通知"},
            {"label": "预发布", "description": "上线前仅允许参与本次测试的成员访问预发布站点"},
        ],
    }, {
        "id": "region", "header": "区域", "question": "选择区域",
        "options": [{"label": name, "description": name} for name in ("华北", "华南")],
    }, {
        "id": "branch", "header": "分支", "question": "选择目标分支",
        "options": [{"label": name, "description": name} for name in ("main", "beta")],
    }]
    handler = _model("request_user_input", {"questions": questions}, ready, release, replies)
    with _native_terminal(tmp_path, repository_root, handler, model="tty-check", route="chat_completions") as term:
        # prompt_toolkit 在 Windows 预留最后一列，按菜单实际可用宽度验证换行和快捷键。
        columns = width + 1 if sys.platform == "win32" else width
        term.resize(TerminalSize(columns=columns, rows=height))
        _start(term, ready, release)
        first = _visible(term, "Question 1/3 (3 unanswered)", "› 1. 正式", "←/→ to navigate questions")
        assert questions[0]["question"] in "".join(first.split())
        assert "Type: string" not in first
        term.write_user(b"\x1b[B\x1b[B")
        bottom = _visible(term, "› 3. None of the above")
        term.write_user(b"\x1b[A")
        second = _visible(term, "› 2. 预发布")
        assert questions[0]["options"][1]["description"] in "".join(second.split())
        if cancel:
            assert "1. 正式" not in bottom
            term.send_key(PtyKey.ESCAPE)
            _finish(term, interrupted=True)
            assert not replies
            return
        term.send_key(PtyKey.TAB)
        _visible(term, "Add notes", "› 2. 预发布")
        term.write_user_text("撤回")
        _visible(term, "› 撤回")
        term.send_key(PtyKey.ESCAPE)
        _visible(term, "› 2. 预发布", "tab to add notes")
        term.send_key(PtyKey.TAB)
        _visible(term, "Add notes")
        term.write_user_text("仅供测试使用")
        term.send_key(PtyKey.ENTER)
        _visible(term, "Question 2/3 (2 unanswered)", "选择区域")
        term.write_user(b"\x1b[D")
        _visible(term, "Question 1/3 (2 unanswered)", "› 2. 预发布")
        _visible(term, "› 仅供测试使用")
        term.write_user(b"\x1b[C\x1b[C")
        _visible(term, "Question 3/3 (2 unanswered)", "› 1. main")
        term.send_key(PtyKey.ENTER)
        _visible(term, "Submit with unanswered questions?", "1 unanswered question", "› 1. Proceed")
        term.write_user(b"2")
        _visible(term, "› 2. Go back")
        term.write_user(b"1")
        _visible(term, "› 1. Proceed")
        assert not replies
        term.send_key(PtyKey.BACKSPACE)
        _visible(term, "Question 2/3 (1 unanswered)", "选择区域")
        term.write_user(b"\x1b[C")
        _visible(term, "Question 3/3 (1 unanswered)", "› 1. main")
        term.send_key(PtyKey.ENTER)
        _visible(term, "Submit with unanswered questions?", "› 1. Proceed")
        term.send_key(PtyKey.ENTER)
        _finish(term)
        snap = term.screen.snapshot()
        history = "\n".join((*snap.scrollback_lines, *snap.visible_lines))
        assert history.count("Questions 2/3 answered") == 1
        assert "answer: 预发布" in history and "note: 仅供测试使用" in history
        assert "选择区域 (unanswered)" in history and "answer: main" in history
        assert "撤回" not in history
    assert [json.loads(reply) for reply in replies] == [{"answers": {
        "target": {"answers": ["预发布", "user_note: 仅供测试使用"]},
        "region": {"answers": []}, "branch": {"answers": ["main"]},
    }}]


@pytest.mark.parametrize(("burst", "answers"), [
    pytest.param("\t验证👩‍💻排版\r", ["窄屏布局", "user_note: 验证👩‍💻排版"], id="notes"),
    pytest.param("\t验证👩‍💻排版", ["窄屏布局", "user_note: 验证👩‍💻排版"], id="notes-after-render"),
    pytest.param("\x1b[B\x1b[B\r自定义答案\r", ["None of the above", "user_note: 自定义答案"], id="other"),
    pytest.param("4", ["None of the above"], id="other-without-notes"),
    pytest.param("\x1b[200~第一行\n第二行\x1b[201~\r", ["窄屏布局", "user_note: 第一行\n第二行"], id="paste"),
])
def test_native_question_accepts_text_in_same_pty_write(tmp_path, repository_root, burst, answers):
    ready, release, replies = threading.Event(), threading.Event(), []
    questions = [{
        "id": key, "header": title, "question": title,
        "options": [{"label": label, "description": label} for label in labels],
    } for key, title, labels in (
        ("target", "选择验证重点", ("逐题导航", "窄屏布局", "添加备注")),
        ("region", "选择区域", ("华北", "华南")),
        ("branch", "选择分支", ("main", "beta")),
    )]
    handler = _model("request_user_input", {"questions": questions}, ready, release, replies)
    with _native_terminal(tmp_path, repository_root, handler, model="tty-check", route="chat_completions") as term:
        term.resize(TerminalSize(columns=52, rows=16))
        _start(term, ready, release)
        _visible(term, "Question 1/3", "4. None of the above")
        term.write_user(b"\x1b[B")
        _visible(term, "› 2. 窄屏布局")
        term.write_user_text(burst)
        if burst.endswith("排版"):
            # 等待组合字符实际绘制，下一帧必须从正确的列更新题号。
            _visible(term, "› 验证👩‍💻排版")
            term.send_key(PtyKey.ENTER)
        _visible(term, "Question 2/3 (2 unanswered)", "› 1. 华北")
        assert not replies
        term.write_user(b"\x1b[B\r")
        _visible(term, "Question 3/3 (1 unanswered)", "› 1. main")
        term.send_key(PtyKey.ENTER)
        _finish(term)
        snap = term.screen.snapshot()
        history = "\n".join((*snap.scrollback_lines, *snap.visible_lines))
        assert history.count("Questions 3/3 answered") == 1
        assert f"answer: {answers[0]}" in history
        if len(answers) > 1:
            note = answers[1].removeprefix("user_note: ")
            assert "note: " + note.replace("\n", "\n          ") in "\n".join(
                line.rstrip() for line in history.splitlines()
            )
    assert [json.loads(reply) for reply in replies] == [{"answers": {
        "target": {"answers": answers}, "region": {"answers": ["华南"]}, "branch": {"answers": ["main"]},
    }}]


def test_native_questions_keep_selection_and_full_note_across_resizes(tmp_path, repository_root):
    ready, release, replies = threading.Event(), threading.Event(), []
    prefix = "a" * 4096
    questions = [{
        "id": "target", "header": "版本", "question": "这次先检查搜索面板的哪部分体验？",
        "options": [{"label": prefix + suffix, "description": "版本"} for suffix in ("甲", "乙")],
    }, {
        "id": "region", "header": "区域", "question": "选择区域",
        "options": [{"label": name, "description": name} for name in ("华北", "华南")],
    }]
    note = "b" * 4093 + "END"
    handler = _model("request_user_input", {"questions": questions}, ready, release, replies)
    with _native_terminal(tmp_path, repository_root, handler, model="tty-check", route="chat_completions") as term:
        term.resize(TerminalSize(columns=88, rows=18))
        _start(term, ready, release)
        _visible(term, "Question 1/2", "› 1.", "甲", "乙")
        term.resize(TerminalSize(columns=32, rows=10))
        _visible(term, "tab note | enter", "› 1.")
        for key, marker, suffix in [(b"\x1b[B", "› 2.", "乙"), (b"\x1b[A", "› 1.", "甲")] * 3:
            term.write_user(key)
            screen = _visible(term, marker, "Question 1/2")
            selected, = (line for line in screen.splitlines() if line.lstrip().startswith("›"))
            assert selected.rstrip().endswith(suffix)
        term.write_user_text("\x1b[B\t\x1b[200~" + note + "\x1b[201~")
        _visible(term, "END")
        term.write_user(b"\x1b[D" * 3 + b"X")
        _visible(term, "Limit 4096", "END")
        term.resize(TerminalSize(columns=88, rows=18))
        _visible(term, "Limit 4096", "END", "乙")
        term.write_user(b"\r2")
        _finish(term)
    assert [json.loads(reply) for reply in replies] == [{"answers": {
        "target": {"answers": [prefix + "乙", "user_note: " + note]}, "region": {"answers": ["华南"]},
    }}]


def test_native_patch_keeps_diff_and_denial_across_resize_and_pager(tmp_path, repository_root):
    ready, release, replies = threading.Event(), threading.Event(), []
    patch = "*** Begin Patch\n*** Update File: delta.txt\n@@\n-old\n+new\n*** End Patch"
    handler = _model("apply_patch", {"patch": patch}, ready, release, replies)
    with _native_terminal(tmp_path, repository_root, handler, model="tty-check", route="chat_completions") as term:
        target = tmp_path / "workspace" / "delta.txt"
        target.write_text("old\n", encoding="utf-8")
        _start(term, ready, release)
        _visible(term, "Yes, proceed", "-old", "+new")
        term.write_user(b"\x1b[B" * 2)
        for width, height in [(52, 16), (32, 10), (20, 7)]:
            term.resize(TerminalSize(columns=width, rows=height))
            screen = _visible(term, "ctrl+a", "delta.txt", "-old", "+new", "› 3.")
            assert screen.count("› 3.") == 1
        term.write_user(b"\x01")
        _visible(term, "P A T C H")
        term.resize(TerminalSize(columns=52, rows=16))
        _visible(term, "-old", "+new")
        term.write_user(b"q")
        _visible(term, "› 3.", "delta.txt")
        term.send_key(PtyKey.ENTER)
        term.resize(TerminalSize(columns=100, rows=26))
        _finish(term)
        assert target.read_text(encoding="utf-8") == "old\n"
    assert len(replies) == 1 and "rejected" in replies[0]


@pytest.mark.parametrize(("width", "height", "decision"), [(100, 26, "rejected"), (50, 14, "cancelled")])
def test_native_mcp_approval_keys_preserve_draft(tmp_path, repository_root, width, height, decision):
    ready, release, replies = threading.Event(), threading.Event(), []
    fixture = FixtureSpec(tmp_path, "sample", "stdio", repository=repository_root)
    servers = {"sample": {
        "command": sys.executable, "args": list(fixture.arguments()), "cwd": str(repository_root),
        "required": True, "enabled_tools": ["ping"], "default_tools_approval_mode": "prompt",
    }}
    handler = _model("mcp__sample__ping", {"value": "仅供验证，不能执行"}, ready, release, replies)
    with _native_terminal(
        tmp_path, repository_root, handler, model="tty-check", route="chat_completions", mcp_servers=servers,
    ) as term:
        term.resize(TerminalSize(columns=width, rows=height))
        _start(term, ready, release)
        screen = _visible(term, "Field 1/1", "ping", "仅供验证，不能执行", "› 1. Allow", "2. Deny", "3. Cancel")
        assert "Always allow" not in screen and "Allow for this session" not in screen
        if decision == "rejected":
            term.write_user(b"\x1b[B")
            _visible(term, "› 2. Deny")
            term.send_key(PtyKey.ENTER)
        else:
            term.send_key(PtyKey.ESCAPE)
        _finish(term)
    assert len(replies) == 1 and f"user {decision} MCP tool call" in replies[0]
    assert not any(fact.event == "tool.started" for fact in read_facts(fixture.facts_path))


@pytest.mark.parametrize("index", [2, 3])
def test_native_mcp_remember_scope_and_details_on_small_screen(tmp_path, repository_root, index):
    ready, release, replies = threading.Event(), threading.Event(), []
    fixture = FixtureSpec(tmp_path, "sample", "stdio", repository=repository_root)
    servers = {"sample": {
        "command": sys.executable, "args": list(fixture.arguments()), "cwd": str(repository_root),
        "required": True, "enabled_tools": ["ping"], "default_tools_approval_mode": "auto",
    }}
    handler = _model("mcp__sample__ping", {"value": "preview-123"}, ready, release, replies)
    with _native_terminal(
        tmp_path, repository_root, handler, model="tty-check", route="chat_completions", mcp_servers=servers,
    ) as term:
        _start(term, ready, release)
        _visible(term, "Allow for this session", "Always allow", "ctrl+a details")
        term.resize(TerminalSize(columns=20, rows=7))
        _visible(term, "sample · ping", "preview-123", "ctrl+a")
        term.write_user(b"\x1b[B" * (index - 1))
        _visible(term, f"› {index}.", f"{index}/5")
        term.write_user(b"\x01")
        _visible(term, "Server: sample")
        term.write_user(b"q")
        _visible(term, f"› {index}.", "ctrl+a")
        term.resize(TerminalSize(columns=100, rows=26))
        _visible(term, f"› {index}.")
        term.send_key(PtyKey.ENTER)
        _finish(term)
    assert sum(fact.event == "tool.started" for fact in read_facts(fixture.facts_path)) == 1


@pytest.mark.parametrize(("decision", "expected", "status"), [
    (PtyKey.ENTER, "21", "Completed"),
    (PtyKey.ESCAPE, "Execution cancelled", "Cancelled"),
    ("5", "Execution declined", "Denied"),
])
def test_builtin_sky_confirms_once_and_preserves_draft(tmp_path, repository_root, decision, expected, status):
    if not os.environ.get("ZYRA_INSTALL_ROOT") or not os.environ.get("ZYRA_BIN"):
        pytest.skip("Requires the staged Sky and CUA runtimes and installer")
    ready, release, replies = threading.Event(), threading.Event(), []
    handler = _model("mcp__cua_repl__js", {"title": "计算结果", "code": "nodeRepl.write(12+9)"},
                     ready, release, replies)
    with _native_terminal(
        tmp_path, repository_root, handler, model="tty-check", route="chat_completions",
        features={"js_repl": True, "computer": True}, arguments=("-s", "workspace-write"),
    ) as term:
        _start(term, ready, release)
        labels = ("1. Allow", "2. Allow scripts for this turn", "3. Allow scripts and window listing for this turn",
                  "4. Allow scripts and computer use for this turn", "5. Deny")
        screen = _visible(term, "Sky · Approval required", "Allow Sky to run this script?", *labels,
                          "enter to submit | esc to cancel")
        assert "Submit" not in screen and "nodeRepl.write(12+9)" in screen
        if decision == "5":
            term.resize(TerminalSize(columns=32, rows=14))
            _visible(term, "nodeRepl.write(12+9)", "Scripts/turn", "List + JS/turn", "Control + JS/turn")
            term.resize(TerminalSize(columns=20, rows=10))
            _visible(term, "Sky · Script", "nodeRepl.write")
            term.resize(TerminalSize(columns=32, rows=10))
            term.send_key(PtyKey.CTRL_N)
            _visible(term, "› 2. Allow scripts for this", "turn")
            term.send_key(PtyKey.CTRL_N)
            _visible(term, "› 3. Allow scripts and window", "listing for this turn")
            term.resize(TerminalSize(columns=58, rows=18))
            _visible(term, *labels, "enter to submit | esc to cancel")
        if isinstance(decision, PtyKey):
            term.send_key(decision)
        else:
            term.write_user_text(decision)
        _visible(term, "计算结果 · " + status)
        _finish(term)
    assert len(replies) == 1 and expected in replies[0]


def test_native_mcp_form_keeps_selection_and_error_visible_after_resize(tmp_path, repository_root):
    ready, release, replies = threading.Event(), threading.Event(), []
    fixture = FixtureSpec(tmp_path, "sample", "stdio", mode="elicitation", repository=repository_root)
    servers = {"sample": {
        "command": sys.executable, "args": list(fixture.arguments()), "cwd": str(repository_root),
        "required": True, "enabled_tools": ["ping"], "default_tools_approval_mode": "approve",
    }}
    handler = _model("mcp__sample__ping", {"value": "普通说明 " * 80}, ready, release, replies)
    with _native_terminal(
        tmp_path, repository_root, handler, model="tty-check", route="chat_completions", mcp_servers=servers,
    ) as term:
        _start(term, ready, release)
        _visible(term, "MCP · sample", "› 1. Color")
        term.resize(TerminalSize(columns=32, rows=10))
        term.write_user(b"\x1b[B" * 4)
        _visible(term, "› 5. Submit")
        term.send_key(PtyKey.ENTER)
        _visible(term, "Required", "› 4. Name")
        term.write_user(b"\x1b[A")
        _visible(term, "› 3. Count")
        term.send_key(PtyKey.ENTER)
        _visible(term, "Count", "› 2")
        term.send_key(PtyKey.BACKSPACE)
        term.write_user_text("9")
        term.send_key(PtyKey.ENTER)
        _visible(term, "Count", "Enter 1–5", "› 9")
        term.resize(TerminalSize(columns=20, rows=7))
        _visible(term, "Count", "Enter 1–5", "› 9")
        term.send_key(PtyKey.ESCAPE)
        _visible(term, "› 3. Count")
        term.write_user(b"\x1b[B" * 4)
        _visible(term, "› 7. Cancel")
        term.send_key(PtyKey.ENTER)
        term.resize(TerminalSize(columns=88, rows=18))
        _finish(term)
    assert [fact.tool for fact in read_facts(fixture.facts_path) if fact.event == "elicitation.completed"] == ["cancel"]
