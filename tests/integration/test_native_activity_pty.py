# -*- coding: utf-8 -*-

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler

import pytest

from tests.integration.test_native_kernel import (
    _native_terminal,
    requires_desktop_cli,
)
from tests.pty import (
    PtyKey,
    TerminalSize,
)


@requires_desktop_cli
@pytest.mark.pty_acceptance
def test_native_activity_stays_compact_across_resize_and_keeps_the_draft(tmp_path, repository_root):
    resume = threading.Event()
    steps = []

    class Model(BaseHTTPRequestHandler):
        def send_event(self, kind, **params):
            data = json.dumps({"type": f"response.{kind}", **params})
            self.wfile.write(f"data: {data}\n\n".encode())
            self.wfile.flush()

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            steps.append(request["input"][-1])
            step = len(steps)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            response = {"id": f"resp_{step}"}
            self.send_event("created", response=response)
            if step == 1:
                title = "**正在检查中文标题与长命令的实时布局，确保状态栏不会遮挡操作提示**"
                reasoning = {"type": "reasoning", "id": "reason", "summary": []}
                self.send_event("output_item.added", item=reasoning)
                self.send_event("reasoning_summary_text.delta", delta=title, summary_index=0)
                resume.wait(12)
                reasoning["summary"] = [{"type": "summary_text", "text": title}]
                self.send_event("output_item.done", item=reasoning)
                search = {"type": "web_search_call", "id": "search"}
                self.send_event("output_item.added", item={**search, "status": "in_progress"})
                self.send_event("output_item.done", item={
                    **search, "status": "completed", "action": {"type": "search", "query": "中文测试查询"},
                })
                self.send_event("output_item.done", item={
                    "type": "function_call", "id": "image", "call_id": "call_1", "name": "view_image",
                    "arguments": json.dumps({"path": "图标.png"}),
                })
            elif step == 2:
                command = (
                    'python -u -c "import time; print(101); time.sleep(0.06); '
                    "print('\\x1b[32m' + str(4200 + 42) + '\\x1b[0m'); time.sleep(2); print(707)\""
                )
                self.send_event("output_item.done", item={
                    "type": "function_call", "id": "cmd", "call_id": "call_2", "name": "exec_command",
                    "arguments": json.dumps({"cmd": command, "yield_time_ms": 6000}),
                })
            else:
                self.send_event("output_item.done", item={
                    "type": "message", "role": "assistant", "id": "answer",
                    "content": [{"type": "output_text", "text": "activity-complete"}],
                })
            usage = {"input_tokens": 8, "output_tokens": 2, "total_tokens": 10}
            self.send_event("completed", response={**response, "usage": usage})

    with _native_terminal(tmp_path, repository_root, Model, model="activity-check", wire_api="responses") as term:
        shutil.copyfile(
            repository_root / "infrastructure/services/configuration_host/assets/static/favicon-96x96.png",
            tmp_path / "workspace" / "图标.png",
        )
        term.resize(TerminalSize(rows=24, columns=44))
        term.write_user_text("检查一下")
        term.send_key(PtyKey.ENTER)
        try:
            narrow = term.wait_for_screen_text("正在检查", timeout=10).visible_text
            assert "… (" in narrow and "esc to interrupt)" in narrow
            term.resize(TerminalSize(rows=24, columns=86))
            term.wait_for_screen_text("长命令的实时布局", timeout=5)
            term.resize(TerminalSize(rows=24, columns=44))
            term.write_user_text("改")
            term.wait_for_screen_text("› 改", timeout=5)
        finally:
            resume.set()
        active = term.wait_for_screen_text("└ 4242", timeout=15).visible_text
        assert "4242[0m" not in active
        assert "Running" in active and "正在检查" not in active
        assert "Searched the web for 中文测试查询" in active
        assert "Viewed image 图标.png" in active
        assert "view_image" not in active and "web_search" not in active
        term.resize(TerminalSize(rows=24, columns=94))
        done = term.wait_for_screen_text("activity-complete", timeout=15).visible_text
        assert "Ran " in done and "Completed" in done and "› 改" in done
        assert done.count("Viewed image") == done.count("Searched the web") == 1
        assert "Running" not in done and "background terminal running" not in done
        term.send_key(PtyKey.BACKSPACE)
    assert len(steps) == 3 and steps[1]["output"][0]["type"] == "input_image"
