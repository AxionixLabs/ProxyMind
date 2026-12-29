import json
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


def _finish(term):
    screen = _visible(term, "interaction-done", "› 保留草稿")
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
        term.resize(TerminalSize(columns=width, rows=height))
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
            _finish(term)
            assert [json.loads(reply) for reply in replies] == [{"answers": {}}]
            return
        term.send_key(PtyKey.TAB)
        _visible(term, "Add notes", "› 预发布")
        term.write_user_text("撤回")
        _visible(term, "› 撤回")
        term.send_key(PtyKey.ESCAPE)
        _visible(term, "› 2. 预发布")
        term.send_key(PtyKey.TAB)
        _visible(term, "Add notes")
        term.write_user_text("仅供测试使用")
        term.send_key(PtyKey.ENTER)
        _visible(term, "Question 2/3 (2 unanswered)", "选择区域")
        term.write_user(b"\x1b[D")
        _visible(term, "Question 1/3 (2 unanswered)", "› 2. 预发布")
        term.write_user(b"\x1b[C\x1b[C")
        _visible(term, "Question 3/3 (2 unanswered)", "› 1. main")
        term.send_key(PtyKey.ENTER)
        _visible(term, "Submit with unanswered questions?", "1 unanswered question", "› 1. Proceed")
        term.send_key(PtyKey.ESCAPE)
        _visible(term, "Question 2/3 (1 unanswered)", "选择区域")
        term.write_user(b"\x1b[C")
        _visible(term, "Question 3/3 (1 unanswered)", "› 1. main")
        term.send_key(PtyKey.ENTER)
        _visible(term, "Submit with unanswered questions?", "› 1. Proceed")
        term.send_key(PtyKey.ENTER)
        _finish(term)
    assert [json.loads(reply) for reply in replies] == [{"answers": {
        "target": {"answers": ["预发布", "user_note: 仅供测试使用"]},
        "region": {"answers": []}, "branch": {"answers": ["main"]},
    }}]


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
