# -*- coding: utf-8 -*-

import errno
import os
import random
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore
from infrastructure.services.configuration_host.app import create_app


PROPERTY_GROUPS = {
    "provider-name": "identity", "provider-id": "identity", "provider-kind": "identity",
    "provider-model": "inference", "provider-route": "inference", "provider-effort": "inference",
    "provider-base-url": "connection", "provider-api-key": "connection",
    "provider-context-window": "capacity", "provider-compact-limit": "capacity",
    "provider-image-input": "capacity", "provider-apply-patch": "capacity",
}


def open_group(page, group):
    control = page.locator(f'[data-property-group="{group}"]')
    if control.get_attribute("aria-expanded") != "true":
        control.click()


def open_property(page, field):
    if field == "service-domain":
        if not page.locator("#service-domain").is_visible():
            page.locator("#service-custom").click()
    else:
        open_group(page, PROPERTY_GROUPS[field])
        trigger = page.locator(f"#{field}-trigger")
        if trigger.get_attribute("aria-expanded") != "true":
            trigger.click()


def fill_property(page, field, value):
    open_property(page, field)
    page.locator(f"#{field}").fill(value)


def open_colony_search(page):
    if page.locator("#provider-search-panel").is_hidden():
        page.locator("#provider-search-toggle").click()


def open_colony_filters(page):
    if page.locator("#provider-filter-panel").is_hidden():
        page.locator("#provider-filter-toggle").click()


def choose_option(page, field, value):
    if field in PROPERTY_GROUPS:
        open_property(page, field)
        popup = page.locator(f"#{field}-editor")
    else:
        if field in ("provider-kind-filter", "provider-status-filter"):
            open_colony_filters(page)
        page.locator(f"#{field}-trigger").click()
        popup = page.locator(f"#{field}-options")
    popup.locator(f'[data-value="{value}"]').click()
    assert page.locator(f"#{field}").input_value() == value


def _bind_browser_socket(sock: socket.socket) -> None:
    """在动态端口段绑定测试服务，避开系统自动分配的浏览器受限端口。"""
    ports = random.Random(0).sample(range(49_152, 65_536), k=16)
    for port in ports:
        try:
            sock.bind(("127.0.0.1", port))
            return
        except OSError as error:
            if error.errno not in (errno.EADDRINUSE, errno.EACCES) or port == ports[-1]:
                raise


@pytest.fixture
def awareness_url(tmp_path):
    app = create_app(ConfigSession(ConfigStore(tmp_path / "config.toml")))
    with socket.socket() as sock:
        _bind_browser_socket(sock)
        sock.listen()
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started and worker.is_alive() and time.monotonic() < deadline:
                time.sleep(.025)
            assert server.started
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            assert not worker.is_alive()


@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_awareness_domains_and_real_config_save(awareness_url, width, height):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(awareness_url)
            page.locator("#awareness[data-optics=ready]").wait_for()
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            playwright.expect(page.locator("#save-pref")).to_be_disabled()
            page.locator(".core").click()
            page.locator(".thought-tools").click()
            playwright.expect(page.locator("#tools")).to_be_visible()
            tool = page.locator("#hosted-tools-perf-engine")
            sandbox = page.locator("#hosted-tools-sandbox-cloud")
            initial = tool.is_checked()
            assert not initial and not sandbox.is_checked()
            page.locator(".capability").filter(has=tool).click()
            assert tool.is_checked() != initial
            assert not sandbox.is_checked()
            page.locator(".capability").filter(has=sandbox).click()
            assert sandbox.is_checked() and tool.is_checked()
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-tools-dirty", "true")
            page.locator(".thought-tools").click()
            playwright.expect(page.locator("#tools")).to_be_hidden()
            playwright.expect(page.locator(".thought-tools")).to_be_focused()
            page.locator("#save-pref").click()
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-dirty", "false")
            response = page.request.get(awareness_url + "/api/pref").json()
            assert response["data"]["hosted_tools"]["groups"]["perf_engine"] != initial
            assert response["data"]["hosted_tools"]["groups"]["sandbox_cloud"] is True
            page.locator(".thought-service").click()
            playwright.expect(page.locator("#service")).to_be_visible()
            fill_property(page, "service-domain", "not-a-domain")
            playwright.expect(page.locator("#service-domain")).to_have_attribute("aria-invalid", "true")
            playwright.expect(page.locator("#save-pref")).to_be_disabled()
            fill_property(page, "service-domain", "https://api.example.com")
            playwright.expect(page.locator("#service-mode")).to_have_text("Custom · draft")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-service-dirty", "true")
            page.keyboard.press("Escape")
            page.locator(".thought-models").click()
            playwright.expect(page.locator("#models")).to_be_visible()
            page.locator("#add-provider").click()
            playwright.expect(page.locator("#provider-editor")).to_be_visible()
            fill_property(page, "provider-name", "Browser Test")
            fill_property(page, "provider-model", "local-test")
            fill_property(page, "provider-api-key", "test-only-secret")
            capacity = page.locator('[data-property-group="capacity"]')
            playwright.expect(page.locator("#provider-context-window")).to_be_hidden()
            capacity.click()
            fill_property(page, "provider-context-window", "128000")
            fill_property(page, "provider-compact-limit", "90000")
            choose_option(page, "provider-image-input", "true")
            choose_option(page, "provider-apply-patch", "false")
            playwright.expect(page.locator("#capacity-summary")).to_contain_text("128")
            capacity.click()
            playwright.expect(page.locator("#provider-compact-limit")).to_be_hidden()
            page.locator("#save-provider").click()
            playwright.expect(page.locator("#provider-editor")).to_be_hidden()
            playwright.expect(page.locator("#models")).to_be_visible()
            row = page.locator('.provider-row[data-provider-id="browser-test"]')
            playwright.expect(row).to_be_visible()
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-service-dirty", "true")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-tools-dirty", "false")
            row.locator('[data-provider-action="activate"]').click()
            playwright.expect(row).to_have_attribute("data-active", "true")
            playwright.expect(page.locator("#active-model")).to_have_text("local-test")
            row.locator('[data-provider-action="edit"]').click()
            playwright.expect(page.locator("#provider-editor")).to_be_visible()
            playwright.expect(page.locator("#provider-overview")).to_be_hidden()
            assert page.locator("#provider-editor").evaluate("(node) => node.parentElement.classList.contains('branch-content')")
            playwright.expect(page.locator("#provider-api-key")).to_have_value("********")
            playwright.expect(page.locator("#provider-context-window")).to_be_hidden()
            open_group(page, "capacity")
            playwright.expect(page.locator("#provider-context-window")).to_have_value("128000")
            playwright.expect(page.locator("#provider-compact-limit")).to_have_value("90000")
            playwright.expect(page.locator("#provider-image-input")).to_have_value("true")
            playwright.expect(page.locator("#provider-apply-patch")).to_have_value("false")
            page.keyboard.press("Escape")
            playwright.expect(page.locator("#provider-editor")).to_be_hidden()
            playwright.expect(page.locator("#models")).to_be_visible()
            playwright.expect(row.locator(".provider-synapse")).to_be_focused()
            old = page.locator('.provider-row[data-provider-id="openai-main"]')
            old.locator('[data-provider-action="edit"]').click()
            page.locator("#delete-provider").click()
            playwright.expect(page.locator("#confirm-dialog")).to_be_visible()
            page.locator("#accept-confirm-dialog").click()
            playwright.expect(page.locator("#provider-editor")).to_be_hidden()
            playwright.expect(old).to_have_count(0)
            result = page.request.get(awareness_url + "/api/pref").json()["data"]
            assert result["active_provider"] == "browser-test"
            assert len(result["providers"]) == 1
            assert "api_key" not in result["providers"][0]
            assert result["providers"][0]["model_context_window"] == 128000
            assert result["providers"][0]["model_auto_compact_token_limit"] == 90000
            assert result["providers"][0]["image_input"] is True
            assert result["providers"][0]["apply_patch"] is False
            page.keyboard.press("Escape")
            page.locator("#save-pref").click()
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-dirty", "false")
            assert page.request.get(awareness_url + "/api/service-config").json()["data"]["domain"] == "https://api.example.com"
            response = page.request.put(awareness_url + "/api/agent", data={
                "session_id": "browser-session", "credential": "browser-device-key",
                "web_url": "https://example.com/chat", "state": "online",
            })
            assert response.ok
            page.locator(".thought-agent").click()
            playwright.expect(page.locator("#agent")).to_be_visible()
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-agent-state", "online")
            playwright.expect(page.locator("#credential")).to_have_value("browser-device-key")
            playwright.expect(page.locator("#credential")).to_have_attribute("type", "password")
            page.locator("#key-toggle").click()
            page.locator("#reveal").click()
            playwright.expect(page.locator("#credential")).to_have_attribute("type", "text")
            page.locator(".thought-agent").click()
            playwright.expect(page.locator("#agent")).to_be_hidden()
            playwright.expect(page.locator("#credential")).to_have_value("")
            playwright.expect(page.locator("#credential")).to_have_attribute("type", "password")
            response = page.request.put(awareness_url + "/api/agent", data={"state": "stopped"})
            assert response.ok
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-agent-state", "stopped", timeout=8000)
            page.locator(".thought-service").click()
            page.mouse.click(5, 5)
            playwright.expect(page.locator("#service")).to_be_hidden()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1280, 800), (320, 640)])
def test_awareness_motion_and_rapid_panel_switch(awareness_url, width, height):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": height}, reduced_motion="no-preference")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            for domain in ("service", "tools", "agent", "models"):
                page.locator(f".thought-{domain}").click()
                playwright.expect(page.locator(f"#{domain}")).to_be_visible()
                page.keyboard.press("Escape")
                playwright.expect(page.locator(f"#{domain}")).to_be_hidden()
            page.locator(".thought-service").click()
            page.keyboard.press("Escape")
            page.locator(".thought-tools").click()
            playwright.expect(page.locator("#tools")).to_be_visible()
            playwright.expect(page.locator("#service")).to_be_hidden()
            page.keyboard.press("Escape")
            page.emulate_media(reduced_motion="reduce")
            playwright.expect(page.locator("#tools")).to_be_hidden()
            page.locator(".thought-models").click()
            panel = page.locator("#models")
            playwright.expect(panel).to_be_visible()
            bounds = panel.bounding_box()
            footer = page.locator(".coherence").bounding_box()
            assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width + 1
            assert bounds["y"] + bounds["height"] <= footer["y"] + 1
            page.keyboard.press("Escape")
            playwright.expect(panel).to_be_hidden()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors
        finally:
            browser.close()


def test_awareness_partial_save_and_unconfirmed_response(awareness_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800}, reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-tools").click()
            tool = page.locator("#hosted-tools-perf-engine")
            initial = tool.is_checked()
            page.locator(".capability").first.click()
            page.keyboard.press("Escape")
            page.locator(".thought-service").click()
            fill_property(page, "service-domain", "https://api.example.com")
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")

            def service_failure(route):
                if route.request.method == "PUT":
                    route.fulfill(status=503, json={"detail": "test failure"})
                else:
                    route.continue_()

            page.route("**/api/service-config", service_failure)
            page.locator("#save-pref").click()
            playwright.expect(page.locator("#pref-status")).to_have_text("Configuration partly saved.")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-tools-dirty", "false")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-service-dirty", "true")
            assert page.request.get(awareness_url + "/api/pref").json()["data"]["hosted_tools"]["groups"]["perf_engine"] != initial
            page.unroute("**/api/service-config", service_failure)

            def malformed_response(route):
                if route.request.method == "PUT":
                    route.fulfill(status=200, json={"ok": True, "data": {}})
                else:
                    route.continue_()

            page.route("**/api/service-config", malformed_response)
            page.locator("#save-pref").click()
            playwright.expect(page.locator("#pref-status")).to_have_text("Configuration save unconfirmed.")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-service-dirty", "true")
            page.unroute("**/api/service-config", malformed_response)
            page.locator("#save-pref").click()
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-dirty", "false")
            assert page.request.get(awareness_url + "/api/service-config").json()["data"]["domain"] == "https://api.example.com"
        finally:
            browser.close()


@pytest.mark.parametrize("path", ["/", "/pref", "/agent"])
@pytest.mark.parametrize("width,height", [(2048,600), (390,844)])
def test_awareness_entry_stays_asleep_until_explicit_selection(awareness_url, path, width, height):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
            page.goto(awareness_url + path)
            root = page.locator("#awareness")
            core = page.locator(".core")
            field = page.locator(".thought-field")
            for _ in range(2):
                playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
                playwright.expect(root).to_have_attribute("data-phase", "sleep")
                playwright.expect(core).to_have_attribute("aria-expanded", "false")
                assert page.locator(".domain-branch:not([hidden])").count() == 0
                assert page.locator(".domain-branch:not([inert])").count() == 0
                assert page.locator(".thought:not([inert])").count() == 0
                assert page.locator(".branch-heading:focus").count() == 0
                mark = core.locator(".core-mark").bounding_box()
                area = field.bounding_box()
                assert abs(mark["x"] + mark["width"]/2 - (area["x"] + area["width"]/2)) <= 2
                assert abs(mark["y"] + mark["height"]/2 - (area["y"] + area["height"]/2)) <= 3
                core.click()
                playwright.expect(root).to_have_attribute("data-phase", "awake")
                assert page.locator(".domain-branch:not([hidden])").count() == 0
                domain = "agent" if path == "/agent" else "models"
                page.locator(f".thought-{domain}").click()
                playwright.expect(page.locator(f"#{domain}")).to_be_visible()
                playwright.expect(root).to_have_attribute("data-phase", "focused")
                page.reload()
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1440,900),(768,768),(390,844),(320,640)])
def test_awareness_pointer_hit_targets_and_models_close(awareness_url,width,height):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            page = browser.new_page(viewport={"width":width,"height":height},reduced_motion="no-preference")
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")

            def hit_targets(scope):
                controls=scope.locator("button:visible:not(:disabled), input:visible:not(:disabled), select:visible:not(:disabled), summary:visible, a[href]:visible")
                for control in controls.all():
                    control.click(trial=True,timeout=5000)

            page.locator(".core").click()
            hit_targets(page.locator(".thought-field"))
            hit_targets(page.locator(".runtime"))
            runtime=page.locator("#runtime-refresh")
            playwright.expect(runtime).not_to_have_attribute("aria-busy", "true")
            with page.expect_request(lambda request: request.url.endswith("/ready")):
                runtime.click()
            playwright.expect(runtime).not_to_have_attribute("aria-busy", "true")
            hit_targets(page.locator(".coherence"))
            for domain in ("service","tools","agent","models"):
                page.locator(f".thought-{domain}").click()
                panel=page.locator(f"#{domain}")
                playwright.expect(panel).to_be_visible()
                hit_targets(panel)
                hit_targets(page.locator(".thought-field"))
                hit_targets(page.locator(".runtime"))
                hit_targets(page.locator(".coherence"))
                assert panel.locator(".branch-content").evaluate("(node) => node.scrollWidth <= node.clientWidth + 1")
                close=page.locator(f".thought-{domain}")
                box=close.bounding_box()
                assert box["width"]>=44 and box["height"]>=44
                close.click()
                playwright.expect(panel).to_be_hidden()

            page.locator(".thought-models").click()
            panel=page.locator("#models")
            close=page.locator(".thought-models")
            page.locator("#add-provider").click()
            playwright.expect(page.locator("#provider-editor")).to_be_visible()
            hit_targets(panel)
            open_group(page, "capacity")
            open_property(page, "provider-compact-limit")
            playwright.expect(page.locator("#provider-compact-limit")).to_be_visible()
            hit_targets(panel)
            page.locator("#provider-compact-limit").scroll_into_view_if_needed()
            assert close.evaluate("(node) => { const r=node.getBoundingClientRect(); return node.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)); }")
            close.click()
            playwright.expect(panel).to_be_hidden()
            playwright.expect(page.locator("#provider-editor")).to_be_hidden()
            playwright.expect(page.locator(".thought-models")).to_be_focused()

            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            fill_property(page, "provider-name", "Discard test")
            close.click()
            playwright.expect(page.locator("#confirm-dialog")).to_be_visible()
            hit_targets(page.locator("#confirm-dialog"))
            page.locator("#cancel-confirm-dialog").click()
            playwright.expect(page.locator("#provider-editor")).to_be_visible()
            playwright.expect(page.locator("#provider-name")).to_have_value("Discard test")
            close.click()
            page.locator("#accept-confirm-dialog").click()
            playwright.expect(panel).to_be_hidden()
            playwright.expect(page.locator("#provider-editor")).to_be_hidden()

            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            page.locator("#cancel-provider-editor").click()
            playwright.expect(page.locator("#provider-editor")).to_be_hidden()
            playwright.expect(panel).to_be_visible()
            close.click()
            playwright.expect(panel).to_be_hidden()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1440,900),(768,768),(390,844),(320,640)])
def test_awareness_awakening_and_perimeter_dismissal(awareness_url,width,height):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            page = browser.new_page(viewport={"width":width,"height":height},reduced_motion="no-preference")
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            root=page.locator("#awareness")
            core=page.locator(".core")
            field=page.locator(".thought-field")
            stage=page.locator(".domain-space")
            branches=page.locator(".domain-branch:not([hidden])")
            nodes=page.locator(".thought")

            def assert_sleep():
                playwright.expect(root).to_have_attribute("data-phase","sleep")
                playwright.expect(root).not_to_have_attribute("data-layout-moving", "")
                assert branches.count()==0
                for node in nodes.all():
                    playwright.expect(node).to_be_hidden()
                mark=core.locator(".core-mark").bounding_box()
                region=stage.bounding_box()
                assert abs(mark["x"]+mark["width"]/2-width/2)<=2
                assert abs(mark["y"]+mark["height"]/2-region["y"]-region["height"]/2)<=2

            assert_sleep()
            assert page.locator(".domain-panel,.panel-skin").count()==0
            core.click()
            playwright.expect(root).to_have_attribute("data-phase","awake")
            assert branches.count()==0
            for node in nodes.all():
                playwright.expect(node).to_be_visible()
                node.click(trial=True)
            for domain in ("models","service","tools","agent"):
                page.locator(f".thought-{domain}").click()
                branch=page.locator(f"#{domain}")
                playwright.expect(branch).to_be_visible()
                playwright.expect(root).to_have_attribute("data-phase","focused")
                assert branches.count()==1
                assert branch.evaluate("(n)=>getComputedStyle(n).backgroundColor")=="rgba(0, 0, 0, 0)"
                assert branch.evaluate("(n)=>getComputedStyle(n).boxShadow")=="none"
                a=field.bounding_box()
                b=branch.bounding_box()
                assert a["y"]+a["height"]<=b["y"]+1
                assert abs(b["x"]+b["width"]/2-width/2)<=2
                assert b["x"]>=15 and b["x"]+b["width"]<=width-15
                for node in nodes.all():
                    node.click(trial=True)
            region=stage.bounding_box()
            page.mouse.click(5,region["y"]+region["height"]/2)
            assert_sleep()
            playwright.expect(core).to_be_focused()

            core.click()
            page.locator(".thought-models").click()
            open_colony_search(page)
            page.locator("#provider-search").click()
            playwright.expect(page.locator("#models")).to_be_visible()
            page.locator("#add-provider").click()
            fill_property(page, "provider-name", "Unsaved")
            page.mouse.click(5,region["y"]+region["height"]/2)
            playwright.expect(page.locator("#confirm-dialog")).to_be_visible()
            page.locator("#cancel-confirm-dialog").click()
            playwright.expect(page.locator("#confirm-dialog")).to_be_hidden()
            playwright.expect(page.locator("#provider-name")).to_have_value("Unsaved")
            page.mouse.click(width-5,region["y"]+region["height"]/2)
            playwright.expect(page.locator("#confirm-dialog")).to_be_visible()
            page.locator("#accept-confirm-dialog").click()
            assert_sleep()
            core.click()
            core.click()
            assert_sleep()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors
        finally:
            browser.close()


def test_ocean_canvas_fallback_preserves_navigation(awareness_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
            page.add_init_script("""const context=HTMLCanvasElement.prototype.getContext;
                HTMLCanvasElement.prototype.getContext=function(type,...args){
                    return type==='webgl2'?null:context.call(this,type,...args);
                };""")
            errors=[]
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-ocean-renderer", "canvas2d")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-optics", "ready")
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            assert page.locator("#ocean").is_hidden()
            page.locator(".core").click()
            page.locator(".thought-tools").click()
            playwright.expect(page.locator("#tools")).to_be_visible()
            before=page.locator("#hosted-tools-perf-engine").is_checked()
            page.locator(".capability").first.click()
            assert page.locator("#hosted-tools-perf-engine").is_checked()!=before
            page.mouse.click(5,400)
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-phase", "sleep")
            assert not errors
        finally:
            browser.close()


def test_ocean_background_drag_does_not_fold(awareness_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1000, "height": 760})
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            root = page.locator("#awareness")
            playwright.expect(root).to_have_attribute("data-phase", "awake")
            page.mouse.move(5, 350)
            page.mouse.down()
            page.mouse.move(5, 480, steps=8)
            page.mouse.move(5, 350, steps=8)
            page.mouse.up()
            playwright.expect(root).to_have_attribute("data-phase", "awake")
            page.mouse.click(5, 350)
            playwright.expect(root).to_have_attribute("data-phase", "sleep")
        finally:
            browser.close()


def test_configuration_remaining_control_contracts(awareness_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser = runner.chromium.launch()
        try:
            page = browser.new_page(viewport={"width":390,"height":844},reduced_motion="reduce")
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            root=page.locator("#awareness")
            page.locator(".core").click()
            page.locator(".thought-tools").click()
            tool=page.locator("#hosted-tools-sandbox-cloud")
            initial=tool.is_checked()
            page.locator(".capability").nth(1).click()
            playwright.expect(root).to_have_attribute("data-sandbox-cloud",str(not initial).lower())
            page.locator(".thought-service").click()
            fill_property(page, "service-domain", "https://example.com")
            playwright.expect(root).to_have_attribute("data-service-state","custom")
            page.locator('[data-clear-target="service-domain"]').click()
            playwright.expect(page.locator("#service-domain")).to_have_value("")
            playwright.expect(root).to_have_attribute("data-service-state","default")
            page.locator("#reload-pref").click()
            playwright.expect(page.locator("#confirm-dialog")).to_be_visible()
            page.locator("#close-confirm-dialog").click()
            playwright.expect(root).to_have_attribute("data-tools-dirty","true")
            page.locator("#reload-pref").click()
            page.locator("#accept-confirm-dialog").click()
            playwright.expect(root).to_have_attribute("data-dirty","false")
            page.locator(".thought-models").click()
            open_colony_search(page)
            page.locator("#provider-search").fill("unlikely-match-123")
            playwright.expect(page.locator("#provider-empty")).to_have_text("No matches")
            page.locator("#provider-search").fill("")
            choose_option(page, "provider-status-filter", "active")
            choose_option(page, "provider-status-filter", "")
            choose_option(page, "provider-kind-filter", "openai")
            choose_option(page, "provider-kind-filter", "")
            page.locator("#add-provider").click()
            fill_property(page, "provider-name", "Control Audit")
            page.locator('[data-clear-target="provider-name"]').click()
            playwright.expect(page.locator("#provider-name")).to_have_value("")
            fill_property(page, "provider-name", "Control Audit")
            playwright.expect(page.locator("#provider-id")).to_have_value("control-audit")
            choose_option(page, "provider-kind", "openai")
            choose_option(page, "provider-route", "responses")
            choose_option(page, "provider-effort", "high")
            fill_property(page, "provider-model", "model")
            page.locator('[data-clear-target="provider-model"]').click()
            playwright.expect(page.locator("#provider-model")).to_have_value("")
            fill_property(page, "provider-base-url", "https://example.com/v1")
            page.locator('[data-clear-target="provider-base-url"]').click()
            playwright.expect(page.locator("#provider-base-url")).to_have_value("")
            fill_property(page, "provider-api-key", "test-only-key")
            page.locator('[data-clear-target="provider-api-key"]').click()
            playwright.expect(page.locator("#provider-api-key")).to_have_value("")
            page.locator("#cancel-provider-editor").click()
            page.locator("#accept-confirm-dialog").click()
            playwright.expect(page.locator("#provider-editor")).to_be_hidden()
            page.locator("#auto-refresh").evaluate("(node) => {node.checked=false;}")
            with page.expect_response(lambda response:response.url.endswith("/api/agent")):
                page.locator(".thought-agent").click()
            with page.expect_response(lambda response:response.url.endswith("/api/agent")):
                page.locator("#refresh").click()
            playwright.expect(page.locator("#refresh")).to_be_enabled()
            page.locator("#auto-refresh").check()
            page.locator("#auto-refresh").uncheck()
            page.locator(".connection-help summary").click()
            playwright.expect(page.locator(".connection-help")).to_have_attribute("open","")
            assert not errors
        finally:
            browser.close()


def test_failed_provider_save_restores_keyboard_focus(awareness_url):
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":390,"height":844},reduced_motion="reduce")
            page.goto(awareness_url+"/pref")
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            fill_property(page, "provider-name", "Focus Audit")
            page.route("**/api/pref/providers",lambda route:route.fulfill(status=503,json={"detail":"test failure"}) if route.request.method=="POST" else route.continue_())
            save=page.locator("#save-provider")
            save.focus()
            save.press("Enter")
            playwright.expect(page.locator("#pref-note")).to_have_text("test failure")
            playwright.expect(save).to_be_enabled()
            playwright.expect(save).to_be_focused()
            playwright.expect(page.locator("#provider-name")).to_have_value("Focus Audit")
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_control_material_targets_and_native_toggle(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url+"/pref")
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            fill_property(page, "provider-name", "Material Audit")
            clear=page.locator('[data-clear-target="provider-name"]')
            box=clear.bounding_box()
            assert box["width"]>=44 and box["height"]>=44
            clear.click(trial=True)
            page.locator("#provider-kind-trigger").click(trial=True)
            assert page.locator(".editor-actions").evaluate("(n)=>getComputedStyle(n).display")=="flex"
            page.locator("#cancel-provider-editor").click()
            page.locator("#accept-confirm-dialog").click()
            page.locator(".thought-agent").click()
            auto=page.locator("#auto-refresh")
            auto.focus()
            before=auto.is_checked()
            auto.press("Space")
            assert auto.is_checked()!=before
            page.locator(".auto-sync").click()
            assert auto.is_checked()==before
            assert page.locator("#agent .branch-content").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
        finally:
            browser.close()

def test_rapid_domain_switch_never_retains_outgoing_controls(awareness_url):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":390,"height":844})
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url+"/pref")
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-models").click()
            for domain in ("tools","service","agent","models","tools"):
                page.locator(f".thought-{domain}").click()
                assert page.locator(".domain-branch:not([hidden])").count()==1
                assert page.locator(".domain-branch:not([inert])").count()==1
                playwright.expect(page.locator(f"#{domain}")).to_be_visible()
                assert page.locator("#credential").input_value()==""
            page.keyboard.press("Escape")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-phase","awake")
            assert page.locator(".domain-branch:not([hidden])").count()==0
            page.set_viewport_size({"width":320,"height":640})
            page.locator(".thought-service").click()
            open_property(page, "service-domain")
            playwright.expect(page.locator("#service-domain")).to_be_visible()
            fill_property(page, "service-domain", "https://example.com")
            assert page.locator("#service .branch-content").evaluate("(node)=>node.scrollWidth<=node.clientWidth+1")
            assert not errors
        finally:
            browser.close()

def test_refraction_preserves_native_fields_and_domain_material(awareness_url):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":390,"height":844},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            root=page.locator("#awareness")
            page.locator(".core").click()
            page.locator(".thought-models").click()
            open_colony_search(page)
            open_colony_filters(page)
            search=page.locator("#provider-search")
            search.fill("test")
            search.fill("")
            material=lambda node: node.evaluate("(n)=>getComputedStyle(n).backgroundImage")
            assert material(search)=="none"
            select=page.locator("#provider-kind-filter-trigger")
            assert material(select)=="none"
            choose_option(page, "provider-kind-filter", "openai")
            choose_option(page, "provider-kind-filter", "")
            search.focus()
            playwright.expect(search).to_be_focused()
            models=search.evaluate("(n)=>getComputedStyle(n).getPropertyValue('--material-rgb').trim()")
            page.locator(".thought-service").click()
            open_property(page, "service-domain")
            domain=page.locator("#service-domain")
            domain.fill("https://example.com")
            assert material(domain)=="none"
            assert domain.evaluate("(n)=>getComputedStyle(n).getPropertyValue('--material-rgb').trim()")!=models
            page.locator('[data-clear-target="service-domain"]').click()
            playwright.expect(domain).to_have_value("")
            assert root.evaluate("(n)=>n.style.getPropertyValue('--refraction-angle')")=="150deg"
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")
            playwright.expect(root).to_have_attribute("data-phase","awake")
            assert root.evaluate("(n)=>n.style.getPropertyValue('--refraction-angle')")==""
        finally:
            browser.close()

def test_optical_depth_draws_webgl2_without_silent_fallback(awareness_url):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch(args=["--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"])
        try:
            page=browser.new_page(viewport={"width":1440,"height":900},reduced_motion="reduce")
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            root=page.locator("#awareness")
            playwright.expect(root).to_have_attribute("data-ocean-renderer","webgl2")
            playwright.expect(root).to_have_attribute("data-optics","ready")
            playwright.expect(page.locator("#ocean")).to_be_visible()
            assert page.locator("#ocean").evaluate("(n)=>{const gl=n.getContext('webgl2');return !!gl&&!gl.isContextLost()&&gl.getError()===gl.NO_ERROR;}")
            page.locator(".core").click()
            page.locator(".thought-tools").click()
            playwright.expect(root).to_have_attribute("data-phase","focused")
            playwright.expect(root).to_have_attribute("data-ocean-renderer","webgl2")
            assert page.locator("#ocean").evaluate("(n)=>n.width*n.height<=482000")
            assert not errors
        finally:
            browser.close()

def test_living_ocean_resumes_without_stale_optical_state(awareness_url):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch(args=["--use-gl=angle","--use-angle=swiftshader","--enable-unsafe-swiftshader"])
        try:
            page=browser.new_page(viewport={"width":800,"height":600})
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            root=page.locator("#awareness")
            playwright.expect(root).to_have_attribute("data-ocean-renderer","webgl2")
            page.locator(".core").click()
            page.locator(".thought-tools").click()
            playwright.expect(root).to_have_attribute("data-phase","focused")
            page.evaluate("window.dispatchEvent(new Event('pagehide'))")
            playwright.expect(root).to_have_attribute("data-suspended","true")
            page.evaluate("window.dispatchEvent(new Event('pageshow'))")
            playwright.expect(root).to_have_attribute("data-suspended","false")
            playwright.expect(root).to_have_attribute("data-phase","focused")
            page.emulate_media(reduced_motion="reduce")
            playwright.expect(root).to_have_attribute("data-ocean-renderer","webgl2")
            assert page.locator("#ocean").evaluate("(n)=>{const gl=n.getContext('webgl2');return !!gl&&!gl.isContextLost()&&gl.getError()===gl.NO_ERROR;}")
            page.keyboard.press("Escape")
            playwright.expect(root).to_have_attribute("data-phase","awake")
            assert not errors
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(768,768),(390,844),(320,640)])
def test_typographic_alignment_and_quiet_agent_controls(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            for name in ("models","service","tools","agent"):
                page.locator(f".thought-{name}").click()
                branch=page.locator(f"#{name}")
                assert branch.locator(".branch-content").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
                heading=branch.locator(".branch-heading h2").bounding_box()
                content=branch.locator(".branch-content").evaluate("(n)=>n.getBoundingClientRect().left+parseFloat(getComputedStyle(n).paddingLeft)")
                assert abs(heading["x"]-content)<=1
            refresh=page.locator("#refresh")
            auto=page.locator(".auto-sync")
            status=page.locator(".resonance-status")
            boxes=[node.bounding_box() for node in (status,refresh,auto)]
            centers=[box["y"]+box["height"]/2 for box in boxes[1:]]
            assert max(centers)-min(centers)<=1
            assert boxes[0]["y"]+boxes[0]["height"]<=boxes[1]["y"]+1
            assert boxes[1]["width"]>=44 and boxes[1]["height"]>=44 and boxes[2]["height"]>=44
            page.mouse.move(0,0)
            for node in (refresh,auto):
                assert node.evaluate("(n)=>getComputedStyle(n).backgroundColor")=="rgba(0, 0, 0, 0)"
                assert node.evaluate("(n)=>getComputedStyle(n).backgroundImage")=="none"
            checkbox=page.locator("#auto-refresh")
            before=checkbox.is_checked()
            checkbox.focus()
            checkbox.press("Space")
            assert checkbox.is_checked()!=before
            assert auto.evaluate("(n)=>getComputedStyle(n).backgroundImage")=="none"
            checkbox.press("Space")
            assert checkbox.is_checked()==before
        finally:
            browser.close()

@pytest.mark.parametrize("width,height,reduced", [(1440,900,"no-preference"),(390,844,"reduce")])
def test_native_action_feedback_keeps_geometry_and_retires_on_exit(awareness_url,width,height,reduced):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion=reduced)
            page.add_init_script("""Object.defineProperty(navigator,'clipboard',{configurable:true,value:{
                writeText:()=>new Promise(resolve=>{window.finishClipboard=resolve})
            }})""")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            assert page.request.put(awareness_url+"/api/agent",data={
                "session_id":"motion-session","credential":"motion-device-key",
                "web_url":"https://example.com/chat","state":"online",
            }).ok
            page.locator(".core").click()
            page.locator(".thought-agent").click()
            playwright.expect(page.locator("#credential")).to_have_value("motion-device-key")
            auto=page.locator("#auto-refresh")
            if auto.is_checked():
                auto.uncheck()
            refresh=page.locator("#refresh")
            page.evaluate("""()=>{const fetchOriginal=window.fetch.bind(window);
                window.fetch=(url,...args)=>url==='/api/agent'?new Promise((resolve,reject)=>{
                    window.finishRefresh=()=>fetchOriginal(url,...args).then(resolve,reject)
                }):fetchOriginal(url,...args)
            }""")
            before=refresh.bounding_box()
            refresh.click()
            playwright.expect(refresh).to_have_attribute("aria-busy","true")
            assert refresh.locator("svg").evaluate("(n)=>getComputedStyle(n).animationName")=="control-rotate"
            if reduced=="reduce":
                assert refresh.locator("svg").evaluate("(n)=>getComputedStyle(n).animationDuration")=="0s"
                assert refresh.evaluate("(n)=>getComputedStyle(n).outlineStyle")=="solid"
            during=refresh.bounding_box()
            assert all(abs(before[k]-during[k])<=1 for k in ("x","y","width","height"))
            page.wait_for_function("typeof window.finishRefresh==='function'")
            page.evaluate("window.finishRefresh()")
            playwright.expect(refresh).to_be_enabled()
            assert refresh.get_attribute("aria-busy") is None
            page.locator("#key-toggle").click()
            reveal=page.locator("#reveal")
            rect=reveal.bounding_box()
            reveal.click()
            playwright.expect(reveal).to_have_attribute("aria-pressed","true")
            playwright.expect(page.locator("#credential")).to_have_attribute("type","text")
            assert all(abs(rect[k]-reveal.bounding_box()[k])<=1 for k in ("x","y","width","height"))
            copy=page.locator("#copy-key")
            size=copy.bounding_box()
            copy.click()
            page.wait_for_function("typeof window.finishClipboard==='function'")
            assert copy.get_attribute("data-copied") is None
            page.evaluate("window.finishClipboard()")
            playwright.expect(copy).to_have_attribute("data-copied","true")
            assert all(abs(size[k]-copy.bounding_box()[k])<=1 for k in ("width","height"))
            page.keyboard.press("Escape")
            playwright.expect(page.locator("#agent")).to_be_hidden()
            assert copy.get_attribute("data-copied") is None
            playwright.expect(page.locator("#credential")).to_have_value("")
            playwright.expect(reveal).to_have_attribute("aria-pressed","false")
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(390,844)])
def test_material_boundaries_preserve_native_control_geometry(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-models").click()
            prop=lambda node,name:node.evaluate("(n,p)=>getComputedStyle(n).getPropertyValue(p).trim()",name)
            open_colony_search(page)
            open_colony_filters(page)
            search=page.locator("#provider-search")
            select=page.locator("#provider-kind-filter-trigger")
            add=page.locator("#add-provider")
            assert prop(search,"--material-rgb")==prop(select,"--material-rgb")==prop(add,"--material-rgb")
            assert prop(search,"border-radius")==prop(select,"border-radius")==prop(add,"border-radius")
            page.mouse.move(0,0)
            before=add.bounding_box()
            rest=prop(add,"background-color")
            add.hover()
            assert prop(add,"background-color")==rest=="rgba(0, 0, 0, 0)"
            after=add.bounding_box()
            assert all(abs(before[k]-after[k])<=1 for k in ("x","y","width","height"))
            page.locator(".thought-service").click()
            open_property(page, "service-domain")
            domain=page.locator("#service-domain")
            assert prop(domain,"--material-rgb")!=prop(search,"--material-rgb")
            domain.fill("invalid-url")
            playwright.expect(domain).to_have_attribute("aria-invalid","true")
            domain.focus()
            assert prop(domain,"border-bottom-color")=="rgb(237, 169, 160)"
            domain.fill("")
            playwright.expect(domain).to_have_attribute("aria-invalid","false")
            page.locator(".thought-agent").click()
            page.mouse.move(0,0)
            for node in (page.locator("#refresh"),page.locator(".auto-sync")):
                assert prop(node,"background-color")=="rgba(0, 0, 0, 0)"
                assert prop(node,"background-image")=="none"
            page.emulate_media(forced_colors="active")
            assert prop(page.locator("#auto-refresh"),"opacity")=="1"
            page.locator(".thought-models").click()
            assert prop(select,"background-image")=="none"
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(768,768),(480,800),(391,844),(320,640)])
def test_precision_targets_status_and_compact_geometry(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            def target(node):
                rect=node.bounding_box()
                assert rect["width"]>=44 and rect["height"]>=44
                return rect
            target(page.locator("#runtime-refresh"))
            reload=page.locator("#reload-pref")
            save=page.locator("#save-pref")
            target(reload)
            playwright.expect(save).to_be_hidden()
            page.locator(".core").click()
            page.locator(".thought-tools").click()
            page.locator(".capability").first.click()
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-dirty","true")
            light=save.locator(".save-light")
            assert light.evaluate("(n)=>getComputedStyle(n).display")!="none"
            assert light.evaluate("(n)=>getComputedStyle(n).opacity")=="1"
            target(save)
            assert save.evaluate("(n)=>Boolean(n.closest('#tools .branch-heading'))")
            page.locator(".capability").first.click()
            playwright.expect(save).to_be_hidden()
            page.locator(".thought-service").click()
            open_property(page, "service-domain")
            field=page.locator("#service-domain")
            field.fill("https://example.com")
            clear=page.locator('[data-clear-target="service-domain"]')
            target(clear)
            clear.focus()
            assert clear.evaluate("(n)=>n.matches(':focus')")
            clear.click()
            playwright.expect(field).to_have_value("")
            page.locator(".thought-agent").click()
            target(page.locator("#refresh"))
            target(page.locator(".auto-sync"))
            assert page.locator("#agent .branch-content").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        finally:
            browser.close()

def test_morphogenesis_rapid_retarget_and_resize_preserve_native_domains(awareness_url):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":1440,"height":900})
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            for i,domain in enumerate(("models","service","tools","agent","tools","models","agent")):
                page.locator(f".thought-{domain}").click()
                playwright.expect(page.locator(f"#{domain}")).to_be_visible()
                assert page.locator(".domain-branch:not([hidden]):not([inert])").count()==1
                if i==2:
                    page.set_viewport_size({"width":390,"height":844})
                if i==4:
                    page.emulate_media(reduced_motion="reduce")
                assert page.locator(f"#{domain} .branch-content").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
            page.keyboard.press("Escape")
            assert page.locator(".domain-branch:not([hidden])").count()==0
            assert page.locator(".domain-branch:not([inert])").count()==0
            assert not errors
        finally:
            browser.close()

def test_morphogenesis_fold_reawakens_without_retired_domains(awareness_url):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":390,"height":844})
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            root=page.locator("#awareness")
            core=page.locator(".core")
            core.click()
            page.locator(".thought-agent").click()
            playwright.expect(root).to_have_attribute("data-phase","focused")
            # Interrupt the optical retirement without waiting for moving hit targets.
            page.evaluate("""async()=>{
                const core=document.querySelector('.core');
                core.click();await Promise.resolve();await Promise.resolve();
                if(document.getElementById('awareness').dataset.phase!=='sleep')
                    throw new Error('fold did not complete');
                if(document.querySelector('.domain-branch:not([hidden]),.domain-branch:not([inert])'))
                    throw new Error('outgoing domain remains interactive');
                core.click();await Promise.resolve();await Promise.resolve();
            }""")
            playwright.expect(root).to_have_attribute("data-phase","awake")
            assert page.locator("#credential").input_value()==""
            page.locator(".thought-tools").click()
            playwright.expect(page.locator("#tools")).to_be_visible()
            page.emulate_media(reduced_motion="reduce")
            page.keyboard.press("Escape")
            playwright.expect(root).to_have_attribute("data-phase","awake")
            page.keyboard.press("Escape")
            playwright.expect(root).to_have_attribute("data-phase","sleep")
            assert not root.evaluate("(n)=>n.hasAttribute('data-layout-moving')")
            assert page.locator(".thought[data-arriving]").count()==0
            page.evaluate("window.dispatchEvent(new Event('pagehide'));window.dispatchEvent(new Event('pageshow'))")
            playwright.expect(root).to_have_attribute("data-phase","sleep")
            assert page.locator(".domain-branch:not([hidden])").count()==0
            assert not errors
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(390,844)])
def test_control_system_dropdown_and_editor_replacement(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-agent").click()
            for selector in ("#refresh",".auto-sync"):
                node=page.locator(selector)
                node.hover()
                assert node.evaluate("(n)=>getComputedStyle(n).backgroundColor")=="rgba(0, 0, 0, 0)"
                page.mouse.down()
                assert node.evaluate("(n)=>getComputedStyle(n).backgroundColor")=="rgba(0, 0, 0, 0)"
                page.mouse.up()
            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            playwright.expect(page.locator("#provider-overview")).to_be_hidden()
            editor=page.locator("#provider-editor")
            playwright.expect(editor).to_be_visible()
            assert editor.evaluate("(n)=>n.parentElement.classList.contains('branch-content')")
            body=editor.locator(".provider-editor-body")
            assert body.evaluate("(n)=>getComputedStyle(n).scrollbarWidth")=="none"
            assert body.evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
            open_property(page, "provider-kind")
            trigger=page.locator("#provider-kind-trigger")
            playwright.expect(trigger).to_have_attribute("aria-expanded","true")
            popup=page.locator("#provider-kind-editor")
            playwright.expect(popup).to_be_visible()
            assert popup.get_attribute("role")=="radiogroup"
            page.keyboard.press("Escape")
            playwright.expect(trigger).to_have_attribute("aria-expanded","false")
            playwright.expect(editor).to_be_visible()
            open_property(page, "provider-effort")
            page.keyboard.press("End")
            page.keyboard.press("Enter")
            assert page.locator("#provider-effort").input_value()=="xhigh"
            page.locator("#cancel-provider-editor").click()
            page.locator("#accept-confirm-dialog").click()
            playwright.expect(page.locator("#provider-overview")).to_be_visible()
            playwright.expect(page.locator("#add-provider")).to_be_focused()
            assert not errors
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_living_property_domain_instruments(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-service").click()
            playwright.expect(page.locator("#service-domain")).to_be_hidden()
            page.locator("#service-custom").click()
            playwright.expect(page.locator("#service-domain")).to_be_focused()
            page.locator("#service-domain").fill("https://example.com")
            playwright.expect(page.locator("#service-custom")).to_have_attribute("aria-pressed","true")
            page.locator("#service-domain-editor .property-done").click()
            playwright.expect(page.locator("#service-domain")).to_be_hidden()
            page.locator("#service-built-in").click()
            playwright.expect(page.locator("#service-domain")).to_have_value("")
            playwright.expect(page.locator("#service-address-property")).to_be_hidden()
            page.locator(".thought-tools").click()
            tool=page.locator("#hosted-tools-perf-engine")
            initial=tool.is_checked()
            page.locator(".capability").first.click()
            assert tool.is_checked()!=initial
            assert page.locator(".capability .conduction-live").first.evaluate("(n)=>getComputedStyle(n).opacity")==("0" if initial else "1")
            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            fill_property(page,"provider-name","Living model")
            open_property(page,"provider-model")
            playwright.expect(page.locator("#provider-name")).to_be_hidden()
            playwright.expect(page.locator("#provider-model")).to_be_focused()
            page.locator("#provider-model").fill("example-model")
            page.locator("#provider-model-editor .property-done").click()
            assert page.locator(".property-editor:not([hidden])").count()==0
            assert page.locator(".property-grid:not([hidden])").count()==1
            assert page.locator("#provider-editor-body").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
            page.locator("#cancel-provider-editor").click()
            page.locator("#accept-confirm-dialog").click()
            playwright.expect(page.locator("#provider-overview")).to_be_visible()
            assert not errors
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_living_properties_spatial_composition(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            for name in ("models","service","tools","agent"):
                page.locator(f".thought-{name}").click()
                branch=page.locator(f"#{name}")
                rect=branch.bounding_box()
                assert abs(rect["width"]-min(1040,width-32))<=1
                assert abs(rect["x"]+rect["width"]/2-width/2)<=2
                assert branch.locator(".branch-content").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            domains=page.locator(".property-domain")
            assert domains.count()==4
            boxes=[node.bounding_box() for node in domains.all()]
            assert all(box["height"]>=44 and box["width"]>=44 for box in boxes)
            assert max(box["y"] for box in boxes)-min(box["y"] for box in boxes)<=1
            assert page.locator(".property-grid:not([hidden])").count()==1
            page.locator('[data-property-group="inference"]').click()
            assert page.locator(".property-grid:not([hidden])").count()==1
            open_property(page,"provider-model")
            playwright.expect(page.locator("#provider-model")).to_be_focused()
            assert page.locator("#provider-editor-body").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_living_property_morphology_preserves_text_row_geometry(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            open_group(page,"inference")
            model=page.locator('[data-property-id="provider-model"]')
            route=page.locator('[data-property-id="provider-route"]')
            effort=page.locator('[data-property-id="provider-effort"]')
            before=[node.bounding_box() for node in (model,route,effort)]
            open_property(page,"provider-model")
            playwright.expect(page.locator("#provider-model")).to_be_focused()
            playwright.expect(page.locator("#provider-model-trigger")).to_be_hidden()
            after=[node.bounding_box() for node in (model,route,effort)]
            for a,b in zip(before,after):
                assert all(abs(a[key]-b[key])<=1 for key in ("x","y","width","height"))
            page.locator("#provider-model").fill("continuity-model")
            page.keyboard.press("Escape")
            playwright.expect(page.locator("#provider-model-trigger")).to_be_focused()
            playwright.expect(page.locator("#provider-model-trigger")).to_contain_text("continuity-model")
            open_property(page,"provider-effort")
            playwright.expect(page.locator("#provider-effort-trigger")).to_be_hidden()
            assert page.locator(".property-editor:not([hidden])").count()==1
            page.keyboard.press("End")
            page.keyboard.press("Enter")
            playwright.expect(page.locator("#provider-effort-trigger")).to_be_focused()
            assert page.locator("#provider-effort").input_value()=="xhigh"
            assert page.locator(".property-editor:not([hidden])").count()==0
            assert page.locator("#provider-editor-body").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(390,844)])
def test_instrument_projection_retires_with_domain(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height})
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            previous=None
            for domain in ("service","tools","agent","models","service"):
                page.locator(f".thought-{domain}").click()
                active=page.locator(f"#{domain}")
                playwright.expect(active).to_be_visible()
                assert page.locator(".domain-branch:not([hidden]):not([inert])").count()==1
                assert active.evaluate("(n)=>{const v=n.style.getPropertyValue('--instrument-growth');return v!==''&&+v>=0&&+v<=1}")
                if previous:
                    assert page.locator(f"#{previous}").evaluate("(n)=>n.hidden&&n.inert&&!n.style.getPropertyValue('--instrument-growth')")
                assert active.locator(".branch-heading").evaluate("(n)=>n===document.activeElement")
                previous=domain
            page.wait_for_function("document.querySelector('#service').style.getPropertyValue('--instrument-growth')==='1'")
            page.locator(".thought-tools").click()
            page.emulate_media(reduced_motion="reduce")
            page.wait_for_function("document.querySelector('#tools').style.getPropertyValue('--instrument-growth')==='1'")
            before=page.locator("#hosted-tools-perf-engine").is_checked()
            page.locator(".capability").first.click()
            assert page.locator("#hosted-tools-perf-engine").is_checked()!=before
            page.keyboard.press("Escape")
            assert page.locator(".domain-branch:not([hidden])").count()==0
            assert page.locator(".domain-branch").evaluate_all("(nodes)=>nodes.every(n=>n.inert&&!n.style.getPropertyValue('--instrument-growth'))")
            assert not errors
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_optical_precision_long_key_and_rotation(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            def publish(key,state="online"):
                assert page.request.put(awareness_url+"/api/agent",data={
                    "session_id":"precision-session","credential":key,
                    "web_url":"https://example.com/chat","state":state,
                }).ok
            key="precision-"+("a"*180)
            publish(key)
            page.locator(".core").click()
            page.locator(".thought-agent").click()
            playwright.expect(page.locator("#credential")).to_have_value(key)
            page.locator("#auto-refresh").check()
            page.locator("#key-toggle").click()
            field=page.locator("#credential")
            reveal=page.locator("#reveal")
            copy=page.locator("#copy-key")
            reveal.click()
            playwright.expect(field).to_have_attribute("type","text")
            boxes=[node.bounding_box() for node in (field,reveal,copy)]
            centers=[b["y"]+b["height"]/2 for b in boxes]
            assert max(centers)-min(centers)<=1
            assert all(b["width"]>=44 and b["height"]>=44 for b in boxes)
            assert page.locator("#agent .branch-content").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
            assert page.locator(".resonance-map").evaluate("(n)=>getComputedStyle(n).color")=="rgb(185, 227, 208)"
            field.focus()
            publish("rotated-device-key")
            playwright.expect(field).to_have_value("rotated-device-key",timeout=10000)
            playwright.expect(field).to_have_attribute("type","password")
            playwright.expect(page.locator("#key-panel")).to_be_hidden()
            playwright.expect(page.locator("#key-toggle")).to_be_focused()
            assert copy.get_attribute("data-copied") is None
            publish("rotated-device-key","error")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-agent-state","error",timeout=10000)
            assert page.locator(".resonance-map").evaluate("(n)=>getComputedStyle(n).color")=="rgb(224, 161, 151)"
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(320,640)])
def test_definitive_optical_control_ownership(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            errors=[]
            page.on("pageerror",lambda error:errors.append(str(error)))
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-tools").click()
            switch=page.locator("#hosted-tools-perf-engine")
            synapse=page.locator(".capability .synapse").first
            before=switch.is_checked()
            page.locator(".capability").first.click()
            assert switch.is_checked()!=before
            assert synapse.evaluate("(n)=>{const s=getComputedStyle(n);return s.backgroundColor==='rgba(0, 0, 0, 0)'&&s.boxShadow==='none'&&s.transform==='none'}")
            page.emulate_media(forced_colors="active")
            playwright.expect(switch).to_be_visible()
            assert switch.evaluate("(n)=>getComputedStyle(n).opacity")== "1"
            playwright.expect(synapse).to_be_hidden()
            switch.focus()
            switch.press("Space")
            assert switch.is_checked()==before
            page.emulate_media(forced_colors="none")
            page.locator(".thought-service").click()
            open_property(page,"service-domain")
            page.locator("#service-domain").fill("https://example.com")
            page.keyboard.press("Escape")
            playwright.expect(page.locator("#service-domain-trigger")).to_be_focused()
            page.locator(".thought-tools").click()
            assert page.locator(".property-editor:not([hidden])").count()==0
            assert page.locator(".domain-branch:not([hidden]):not([inert])").count()==1
            assert not errors
        finally:
            browser.close()

@pytest.mark.skipif(not os.environ.get("AWARENESS_VISUAL_DIR"), reason="visual evidence requires an explicit output directory")
@pytest.mark.parametrize("width,height", [(2560,1440),(1440,900),(390,844),(320,640)])
def test_definitive_visual_evidence(awareness_url,width,height):
    """Capture the actual browser surface, with synthetic configuration only."""
    playwright=pytest.importorskip("playwright.sync_api")
    out=Path(os.environ["AWARENESS_VISUAL_DIR"])/f"{width}x{height}"
    out.mkdir(parents=True,exist_ok=True)
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        context=browser.new_context(
            viewport={"width":width,"height":height},
            reduced_motion="no-preference",
            record_video_dir=str(out),
            record_video_size={"width":width,"height":height},
        )
        page=context.new_page()
        errors=[]
        page.on("pageerror",lambda error:errors.append(str(error)))
        def capture(name):
            page.screenshot(path=str(out/f"{name}.png"))
        def domain(name):
            page.locator(f".thought-{name}").click()
            playwright.expect(page.locator(f"#{name}")).to_be_visible()
            page.wait_for_function("""name=>{
                const root=document.querySelector('#awareness');
                const section=document.getElementById(name);
                return !root.hasAttribute('data-layout-moving') &&
                    section.style.getPropertyValue('--instrument-growth')==='1';
            }""",arg=name)
            assert page.locator(".domain-branch:not([hidden]):not([inert])").count()==1
        try:
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            capture("01-sleep")
            page.locator(".core").click()
            page.locator(".thought-models:not([data-arriving])").wait_for()
            capture("02-awake")
            domain("models")
            page.locator("#add-provider").click()
            fill_property(page,"provider-name","Ocean Example")
            open_property(page,"provider-id")
            playwright.expect(page.locator("#provider-id")).to_be_editable()
            capture("03-new-provider-id-active")
            page.keyboard.press("Escape")
            fill_property(page,"provider-model","example-model")
            fill_property(page,"provider-api-key","synthetic-visual-key")
            page.locator("#save-provider").click()
            playwright.expect(page.locator("#provider-editor")).to_be_hidden()
            state=page.locator(".provider-row[data-state=active-incomplete] .synapse-state")
            if state.count():
                assert state.evaluate("(n)=>getComputedStyle(n).overflowWrap")=="normal"
                assert state.evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
            capture("03-models")
            colony_row=page.locator('.provider-row[data-provider-id="ocean-example"]')
            colony_node=colony_row.locator(".provider-synapse")
            colony_node.hover()
            page.wait_for_timeout(280)
            capture("03-colony-hover")
            page.locator("#add-provider").hover()
            capture("03-colony-add-hover")
            open_colony_search(page)
            page.locator("#provider-search").fill("Ocean")
            playwright.expect(colony_row).to_be_visible()
            page.wait_for_timeout(280)
            capture("03-colony-search")
            page.locator("#provider-search").fill("")
            page.keyboard.press("Escape")
            open_colony_filters(page)
            page.locator("#provider-kind-filter-trigger").click()
            playwright.expect(page.locator("#provider-kind-filter-options")).to_be_visible()
            page.wait_for_timeout(180)
            capture("03-colony-filter-options")
            page.keyboard.press("Escape")
            page.locator("#provider-filter-toggle").click()
            colony_node.click()
            capture("04-editor-collapsed")
            for group in ("identity","inference","connection","capacity"):
                open_group(page,group)
                capture("04-"+group+"-rest")
                for field,owner in PROPERTY_GROUPS.items():
                    if owner!=group:
                        continue
                    if field=="provider-id":
                        trigger=page.locator("#provider-id-trigger")
                        playwright.expect(trigger).to_be_disabled()
                        assert trigger.evaluate("(n)=>getComputedStyle(n).opacity")=="1"
                        assert trigger.locator(".property-mark").evaluate("(n)=>getComputedStyle(n).visibility")=="hidden"
                        capture("04-provider-id-readonly")
                        continue
                    open_property(page,field)
                    capture("04-"+field+"-active")
                    page.keyboard.press("Escape")
            page.locator("#cancel-provider-editor").click()
            playwright.expect(page.locator("#provider-overview")).to_be_visible()
            use=colony_row.locator(".synapse-use")
            playwright.expect(use).to_be_enabled()
            use.hover()
            page.wait_for_timeout(280)
            capture("04-colony-use-hover")
            use.click()
            playwright.expect(colony_row).to_have_attribute("data-state","active")
            page.wait_for_timeout(280)
            capture("04-colony-active")
            domain("service")
            capture("05-service-builtin")
            open_property(page,"service-domain")
            page.locator("#service-domain").fill("https://api.example.com")
            capture("06-service-custom")
            page.keyboard.press("Escape")
            domain("tools")
            capture("07-tools")
            page.locator(".capability").first.click()
            capture("08-tools-toggle")
            page.locator(".capability").nth(1).click()
            capture("08-tools-both")
            domain("agent")
            capture("09-agent-disconnected")
            guide=page.locator(".connection-help")
            summary=guide.locator("summary")
            summary.click()
            # The native details state changes before its optical reveal settles.
            page.wait_for_function("""()=>{
                const guide=document.querySelector('.connection-help');
                if(!guide.open)return false;
                const end=guide.lastElementChild.getBoundingClientRect();
                const bounds=guide.getBoundingClientRect();
                return end.height>0 && end.bottom<=bounds.bottom+1;
            }""")
            last=guide.locator("p").last
            last.scroll_into_view_if_needed()
            playwright.expect(last).to_be_in_viewport()
            capture("09-agent-guide")
            summary.click()
            page.wait_for_function("!document.querySelector('.connection-help').open")
            assert page.request.put(awareness_url+"/api/agent",data={
                "session_id":"visual-session","credential":"synthetic-device-key",
                "web_url":"https://example.com/chat","state":"online",
            }).ok
            page.locator("#refresh").click()
            playwright.expect(page.locator("#key-toggle")).to_be_enabled()
            capture("09-agent")
            page.locator("#key-toggle").click()
            capture("10-agent-key")
            page.locator("#reveal").click()
            capture("10-agent-key-revealed")
            page.locator("#reveal").click()
            page.locator("#auto-refresh").uncheck()
            capture("10-agent-auto-off")
            page.keyboard.press("Escape")
            playwright.expect(page.locator("#agent")).to_be_hidden()
            page.keyboard.press("Escape")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-phase","sleep")
            # Wait for the visual tail, not just the logical sleep state.
            page.wait_for_timeout(550)
            capture("11-retirement")
            assert not errors
        finally:
            context.close()
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_brand_and_bounded_bloom_layout(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            logo=page.locator(".identity-logo")
            playwright.expect(logo).to_be_visible()
            page.wait_for_function("document.querySelector('.identity-logo').naturalWidth>0")
            assert "Living Ocean" not in page.title()
            assert "Living Ocean" not in page.locator(".identity").inner_text()
            def positions():
                return page.locator(".thought").evaluate_all("""nodes=>nodes.map(n=>{
                    const r=n.getBoundingClientRect();
                    return {domain:n.dataset.domain,x:r.x+r.width/2,y:r.y+r.height/2,
                        left:r.left,right:r.right,top:r.top,bottom:r.bottom,
                        offset:n.style.getPropertyValue('--bloom-x')+','+n.style.getPropertyValue('--bloom-y')};
                })""")
            page.locator(".core").click()
            first=positions()
            assert len({n["offset"] for n in first})>1
            core=page.locator(".core").bounding_box()
            cx=core["x"]+core["width"]/2
            cy=core["y"]+core["height"]/2
            for n in first:
                assert (n["x"]<cx)==(n["domain"] in ("models","tools"))
                assert (n["y"]<cy)==(n["domain"] in ("models","service"))
                assert n["left"]>=0 and n["right"]<=width and n["top"]>=0 and n["bottom"]<=height
            page.locator(".thought-models").click()
            page.keyboard.press("Escape")
            assert [n["offset"] for n in positions()]==[n["offset"] for n in first]
            page.locator(".core").click()
            page.locator(".core").click()
            assert [n["offset"] for n in positions()]!=[n["offset"] for n in first]
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(2560,1440),(1440,900),(768,768),(390,844),(320,640)])
def test_domain_working_region_intrinsic_geometry(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            body=page.locator("#provider-editor-body")
            actions=page.locator("#provider-editor .editor-actions")
            def assert_compact():
                b,a=body.bounding_box(),actions.bounding_box()
                assert 0<=a["y"]-(b["y"]+b["height"])<=20
                assert body.evaluate("(n)=>getComputedStyle(n).overflowY")=="visible"
                assert page.locator("#models .branch-content").evaluate("(n)=>getComputedStyle(n).overflowY")=="auto"
            assert_compact()
            open_group(page,"identity")
            assert_compact()
            page.locator("#cancel-provider-editor").click()
            playwright.expect(page.locator("#provider-overview")).to_be_visible()
            page.locator(".thought-agent").click()
            guide=page.locator(".connection-help")
            guide.locator("summary").click()
            region=page.locator("#agent .branch-content")
            region.evaluate("(n)=>{n.tabIndex=0;n.focus()}")
            assert region.evaluate("(n)=>getComputedStyle(n).outlineStyle")=="none"
            assert guide.evaluate("(n)=>getComputedStyle(n).borderTopWidth")=="0px"
            assert abs(guide.bounding_box()["width"]-region.evaluate("(n)=>n.clientWidth-parseFloat(getComputedStyle(n).paddingLeft)-parseFloat(getComputedStyle(n).paddingRight)"))<=2
            assert region.evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
            field=page.locator(".thought-field").bounding_box()
            assert field["height"]>=(150 if width>740 else 110)
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_inline_text_instrument_material_and_baseline(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            fill_property(page,"provider-model","example-model")
            page.keyboard.press("Escape")
            trigger=page.locator("#provider-model-trigger")
            value=trigger.locator(".property-value")
            mark=trigger.locator(".property-mark")
            before=value.bounding_box()
            before_mark=mark.bounding_box()
            open_property(page,"provider-model")
            field=page.locator("#provider-model")
            done=page.locator("#provider-model-editor .property-done")
            after=field.bounding_box()
            after_mark=done.bounding_box()
            assert abs(before["x"]-after["x"])<=1
            assert abs(before["y"]+before["height"]/2-after["y"]-after["height"]/2)<=1
            assert all(abs(before_mark[k]-after_mark[k])<=1 for k in ("x","y","width","height"))
            def no_frame():
                style=field.evaluate("""n=>{const s=getComputedStyle(n);return {
                    color:s.backgroundColor,image:s.backgroundImage,shadow:s.boxShadow,
                    border:s.borderTopWidth,outline:s.outlineStyle}}""")
                assert style=={"color":"rgba(0, 0, 0, 0)","image":"none","shadow":"none","border":"0px","outline":"none"}
            no_frame()
            field.hover()
            no_frame()
            field.fill("")
            no_frame()
            field.fill("new-model")
            done.click()
            playwright.expect(trigger).to_be_focused()
            playwright.expect(value).to_have_text("new-model")
            open_property(page,"provider-model")
            page.emulate_media(forced_colors="active")
            assert field.evaluate("(n)=>getComputedStyle(n).outlineStyle")=="solid"
            assert page.locator("#provider-editor-body").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
        finally:
            browser.close()

@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_optical_focus_and_feedback_never_cover_working_region(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            core=page.locator(".core")
            core.focus()
            assert core.evaluate("(n)=>getComputedStyle(n).outlineStyle")=="none"
            assert core.locator(".core-mark").evaluate("(n)=>getComputedStyle(n,'::after').borderRadius")=="50%"
            core.press("Enter")
            page.locator(".thought-models").click()
            page.locator("#add-provider").click()
            fill_property(page,"provider-name","Visual feedback")
            fill_property(page,"provider-model","visual-model")
            fill_property(page,"provider-api-key","synthetic-key")
            page.locator("#save-provider").click()
            playwright.expect(page.locator("#provider-overview")).to_be_visible()
            notice=page.locator("#toast-stage")
            playwright.expect(notice).to_contain_text("Provider Saved")
            assert notice.evaluate("(n)=>Boolean(n.closest('.coherence'))")
            assert notice.evaluate("(n)=>getComputedStyle(n).position")!="fixed"
            branch=page.locator("#models").bounding_box()
            footer=page.locator(".coherence").bounding_box()
            assert branch["y"]+branch["height"]<=footer["y"]+1
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")
            playwright.expect(core).to_be_focused()
            assert core.evaluate("(n)=>getComputedStyle(n).outlineStyle")=="none"
            page.emulate_media(forced_colors="active")
            assert core.evaluate("(n)=>getComputedStyle(n).outlineStyle")=="solid"
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_custom_domain_direct_save_and_retry_preserve_draft(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height})
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-service").click()
            field=page.locator("#service-domain")
            save=page.locator("#save-pref")
            mode=page.locator("#service-mode")
            page.locator("#service-custom").click()
            field.fill("example.com")
            playwright.expect(save).to_be_disabled()
            field.fill("http://192.168.2.83:8080/")
            playwright.expect(save).to_be_enabled()

            def mismatched_response(route):
                if route.request.method=="PUT":
                    route.fulfill(status=200,json={"ok":True,"data":{"domain":"https://old.example.com"}})
                else:
                    route.continue_()
            page.route("**/api/service-config",mismatched_response)
            save.click()
            playwright.expect(page.locator("#pref-status")).to_have_text("Configuration save unconfirmed.")
            playwright.expect(page.locator("#pref-note")).to_contain_text("does not match")
            playwright.expect(mode).to_have_text("Custom · draft")
            playwright.expect(field).to_have_value("http://192.168.2.83:8080/")
            playwright.expect(save).to_be_enabled()
            page.unroute("**/api/service-config",mismatched_response)
            save.click()
            playwright.expect(mode).to_have_text("Custom")
            playwright.expect(save).to_be_disabled()
            assert page.request.get(awareness_url+"/api/service-config").json()["data"]["domain"]=="http://192.168.2.83:8080"
            page.reload()
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-service").click()
            playwright.expect(field).to_have_value("http://192.168.2.83:8080")
            page.locator("#service-built-in").click()
            playwright.expect(save).to_be_enabled()
            save.click()
            playwright.expect(mode).to_have_text("Built-in")
            playwright.expect(save).to_be_disabled()
            assert page.request.get(awareness_url+"/api/service-config").json()["data"]["domain"]==""
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_contextual_configuration_commit_follows_drafts_without_footer_actions(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            save=page.locator("#save-pref")
            reload=page.locator("#reload-pref")
            commit=page.locator("#configuration-commit")
            playwright.expect(commit).to_be_hidden()
            assert reload.evaluate("(n)=>Boolean(n.closest('.surface-chrome'))")
            assert page.locator(".coherence button").count()==0
            page.locator(".core").click()
            page.locator(".thought-service").click()
            fill_property(page,"service-domain","http://localhost:8080")
            playwright.expect(save).to_be_enabled()
            playwright.expect(commit).to_be_visible()
            assert commit.evaluate("(n)=>Boolean(n.closest('#service .branch-heading'))")
            # Leaving the editor must preserve the draft and a single action.
            page.locator(".thought-tools").click()
            page.locator(".capability").first.click()
            assert commit.evaluate("(n)=>Boolean(n.closest('#tools .branch-heading'))")
            playwright.expect(page.locator("#commit-status")).to_contain_text("Service + Tools")
            page.locator(".core").click()
            assert commit.evaluate("(n)=>Boolean(n.closest('#configuration-home'))")
            assert page.locator("#save-pref").count()==1
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert save.bounding_box()["y"]<height/3
            save.click()
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-dirty","false")
            playwright.expect(commit).to_be_hidden()
            assert page.request.get(awareness_url+"/api/service-config").json()["data"]["domain"]=="http://localhost:8080"
            page.locator(".core").click()
            page.locator(".thought-service").click()
            page.locator("#service-built-in").click()
            playwright.expect(commit).to_be_visible()
            assert commit.evaluate("(n)=>Boolean(n.closest('#service .branch-heading'))")
            save.click()
            playwright.expect(commit).to_be_hidden()
            assert page.request.get(awareness_url+"/api/service-config").json()["data"]["domain"]==""
        finally:
            browser.close()


@pytest.mark.parametrize("width,height", [(1440,900),(390,844),(320,640)])
def test_living_colony_disclosures_and_unframed_nodes(awareness_url,width,height):
    playwright=pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runner:
        browser=runner.chromium.launch()
        try:
            page=browser.new_page(viewport={"width":width,"height":height},reduced_motion="reduce")
            page.goto(awareness_url)
            playwright.expect(page.locator("#pref-status")).to_contain_text("loaded")
            page.locator(".core").click()
            page.locator(".thought-models").click()
            search=page.locator("#provider-search")
            filters=page.locator("#provider-filter-panel")
            playwright.expect(search).to_be_hidden()
            playwright.expect(filters).to_be_hidden()
            open_colony_search(page)
            playwright.expect(search).to_be_focused()
            search.fill("unlikely-colony-query")
            page.keyboard.press("Escape")
            playwright.expect(search).to_be_hidden()
            playwright.expect(page.locator("#provider-search-toggle")).to_have_attribute("data-filtered","true")
            playwright.expect(page.locator("#provider-empty")).to_have_text("No matches")
            open_colony_search(page)
            playwright.expect(search).to_have_value("unlikely-colony-query")
            search.fill("")
            page.keyboard.press("Escape")
            open_colony_filters(page)
            for field in ("provider-kind-filter","provider-status-filter"):
                trigger=page.locator(f"#{field}-trigger")
                trigger.click()
                playwright.expect(page.locator(f"#{field}-options")).to_be_visible()
                assert trigger.evaluate("""n=>{const s=getComputedStyle(n);return s.backgroundColor==='rgba(0, 0, 0, 0)'&&s.backgroundImage==='none'&&s.boxShadow==='none'&&s.borderTopWidth==='0px'}""")
                trigger.press("Escape")
                playwright.expect(trigger).to_be_focused()
            choose_option(page,"provider-status-filter","incomplete")
            page.locator("#provider-filter-toggle").click()
            playwright.expect(filters).to_be_hidden()
            playwright.expect(page.locator("#provider-filter-toggle")).to_have_attribute("data-filtered","true")
            choose_option(page,"provider-status-filter","")
            page.locator("#provider-filter-toggle").click()
            row=page.locator(".provider-row").first
            node=row.locator(".provider-synapse")
            before=row.bounding_box()
            node.hover()
            def unframed(control):
                assert control.evaluate("""n=>{const s=getComputedStyle(n);return s.backgroundColor==='rgba(0, 0, 0, 0)'&&s.backgroundImage==='none'&&s.boxShadow==='none'}""")
            unframed(node)
            for control in (page.locator("#provider-search-toggle"),page.locator("#provider-filter-toggle"),page.locator("#add-provider")):
                control.hover()
                unframed(control)
                box=control.bounding_box()
                page.mouse.move(box["x"]+box["width"]/2,box["y"]+box["height"]/2)
                page.mouse.down()
                unframed(control)
                # Cancel the press outside the button without activating it.
                page.mouse.move(1,1)
                page.mouse.up()
            node.hover()
            assert row.evaluate("(n)=>getComputedStyle(n).borderBottomWidth")=="0px"
            assert page.locator(".synapse-edit-mark").count()==0
            after=row.bounding_box()
            assert all(abs(before[k]-after[k])<=1 for k in ("x","y","width","height"))
            assert page.locator(".provider-grid").evaluate("(n)=>getComputedStyle(n,'::before').content")=="none"
            assert page.locator("#models .branch-content").evaluate("(n)=>n.scrollWidth<=n.clientWidth+1")
            node.focus()
            node.press("Enter")
            playwright.expect(page.locator("#provider-editor")).to_be_visible()
        finally:
            browser.close()
