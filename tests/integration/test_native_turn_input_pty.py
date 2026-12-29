import contextlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler

import pytest
from prompt_toolkit.utils import get_cwidth

from protocol.schema.turn_inputs import MAX_USER_INPUT_TEXT_CHARS
from tests.integration.test_native_kernel import (
    _native_terminal,
    _send_chat_reply,
    requires_desktop_cli,
)
from tests.pty import (
    PtyKey,
    TerminalHarness,
    TerminalSize,
)

pytestmark = [requires_desktop_cli, pytest.mark.pty_acceptance]


def _model(requests, *, started=None, release=None):
    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append([msg["content"] for msg in body["messages"] if msg["role"] == "user"])
            if len(requests) == 1 and started is not None:
                started.set()
                assert release.wait(timeout=20)
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                _send_chat_reply(self, body["model"], {"role": "assistant", "content": "完成验收"})

    return Model


def _visible(term: TerminalHarness, *parts: str, draft: str | None = None) -> str:
    deadline = time.monotonic() + 15
    while True:
        screen = term.screen.snapshot()
        cursor = screen.cursor
        if all(part in screen.visible_text for part in parts) and (draft is None or (
            not cursor.hidden
            and screen.visible_lines[cursor.row].rstrip() == f"› {draft}"
            and cursor.column == get_cwidth(f"› {draft}")
        )):
            return screen.visible_text
        if time.monotonic() >= deadline:
            pytest.fail(f"Missing {parts!r} or focused draft {draft!r}, {cursor}\n{screen.visible_text}")
        time.sleep(0.02)


@pytest.mark.parametrize(("width", "height"), [(100, 26), (42, 17)])
def test_escape_sends_only_unconsumed_steer_once(tmp_path, repository_root, width, height):
    started, release = threading.Event(), threading.Event()
    requests = []
    handler = _model(requests, started=started, release=release)
    with _native_terminal(tmp_path, repository_root, handler, model="tty-check", route="chat_completions") as term:
        term.resize(TerminalSize(columns=width, rows=height))
        try:
            term.write_user_text("等待处理")
            term.send_key(PtyKey.ENTER)
            assert started.wait(timeout=15)
            term.write_user_text("追加核查")
            term.send_key(PtyKey.ENTER)
            screen = _visible(term, "after next tool call", "(press esc", "↳ 追加核查")
            assert "› 追加核查" not in screen
            term.send_key(PtyKey.ESCAPE)
            _visible(term, "› 追加核查", "完成验收")
        finally:
            release.set()
        term.write_user_text("验证焦点")
        screen = _visible(term, "完成验收", draft="验证焦点")
        assert screen.count("追加核查") == 1
        assert "↳" not in screen and "Delivery unconfirmed" not in screen
        term.send_key(PtyKey.CTRL_C)
    assert len(requests) == 2
    assert requests[0][-1] == "等待处理" and requests[1].count("追加核查") == 1


@pytest.mark.parametrize(("width", "parallel"), [(100, False), (46, True)])
def test_rejected_attachment_restores_draft_for_manual_retry(tmp_path, repository_root, width, parallel):
    requests = []
    path = tmp_path / "测试.txt"
    # 原文加附件超过服务端的字符上限，删到一个字后恰好能提交。
    content = "v" * (MAX_USER_INPUT_TEXT_CHARS - len(path.name + "\n校"))
    path.write_text(content, encoding="utf-8")
    with _native_terminal(
        tmp_path, repository_root, _model(requests), model="tty-check", route="chat_completions",
        arguments=("-i", str(path), "校验小稿"),
    ) as term:
        term.resize(TerminalSize(columns=width, rows=19))
        if parallel:
            term.write_user_text("新的草稿")
            screen = _visible(term, "Unsent drafts", "↳ 校验小稿", "Clear your draft first", draft="新的草稿")
            assert "Queued" not in screen and screen.count("校验小稿") == 1
            term.send_key(PtyKey.ALT_UP)
            term.send_key(PtyKey.ESCAPE)
            term.write_user_text("/保留")
            _visible(term, "↳ 校验小稿", draft="新的草稿/保留")
            term.send_key(PtyKey.CTRL_C)
            _visible(term, "alt + ↑ edit last draft")
            term.send_key(PtyKey.ESCAPE)
            term.write_user_text("/resume")
            _visible(term, "Resume a session", draft="/resume")
            term.send_key(PtyKey.CTRL_C)
            _visible(term, "alt + ↑ edit last draft")
            term.send_key(PtyKey.ALT_UP)
        screen = _visible(term, "■ Input exceeds", draft="校验小稿")
        assert "turn.failed" not in screen and "JSON-RPC" not in screen
        assert "Unsent drafts" not in screen and screen.count("校验小稿") == 1
        if parallel:
            term.resize(TerminalSize(columns=100, rows=19))
            message = f"■ Input exceeds the maximum length of {MAX_USER_INPUT_TEXT_CHARS} characters."
            wide = _visible(term, message, draft="校验小稿")
            assert wide.count("■ Input exceeds") == wide.count("校验小稿") == 1
        assert not requests
        path.unlink()
        for _ in range(3):
            term.send_key(PtyKey.BACKSPACE)
        _visible(term, draft="校")
        term.send_key(PtyKey.ENTER)
        screen = _visible(term, "完成验收")
        assert "校验小稿" not in screen and screen.count("› 校") == 1
    assert len(requests) == 1 and requests[0][-1] == f"校\n{path.name}\n{content}"


def test_oversized_paste_stays_folded_and_can_be_deleted(tmp_path, repository_root):
    requests = []
    with _native_terminal(
        tmp_path, repository_root, _model(requests), model="tty-check", route="chat_completions",
    ) as term:
        term.resize(TerminalSize(columns=46, rows=16))
        term.write_user_text("请核对")
        term.write_user(b"\x1b[200~" + b"x" * MAX_USER_INPUT_TEXT_CHARS + b"\x1b[201~")
        folded = f"请核对[Pasted Content {MAX_USER_INPUT_TEXT_CHARS} chars]"
        _visible(term, draft=folded)
        term.send_key(PtyKey.ENTER)
        screen = _visible(term, f"({MAX_USER_INPUT_TEXT_CHARS + 3} provided)", draft=folded)
        assert "xxxx" not in screen and not requests
        term.send_key(PtyKey.BACKSPACE)
        term.write_user_text("修订")
        _visible(term, draft="请核对修订")
        term.send_key(PtyKey.ENTER)
        _visible(term, "完成验收")
    assert len(requests) == 1 and requests[0][-1] == "请核对修订"
