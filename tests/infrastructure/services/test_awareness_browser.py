# -*- coding: utf-8 -*-

import socket
import threading
import time

import pytest
import uvicorn

from infrastructure.config.session import ConfigSession
from infrastructure.config.store import ConfigStore
from infrastructure.services.configuration_host.app import create_app


@pytest.fixture
def awareness_url(tmp_path):
    app = create_app(ConfigSession(ConfigStore(tmp_path / "config.toml")))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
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
            page.locator(".thought-tools").click()
            playwright.expect(page.locator("#tools")).to_be_visible()
            tool = page.locator("#hosted-tools-perf-engine")
            initial = tool.is_checked()
            page.locator(".capability").first.click()
            assert tool.is_checked() != initial
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-tools-dirty", "true")
            page.keyboard.press("Escape")
            playwright.expect(page.locator("#tools")).to_be_hidden()
            playwright.expect(page.locator(".thought-tools")).to_be_focused()
            page.locator("#save-pref").click()
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-dirty", "false")
            response = page.request.get(awareness_url + "/api/pref").json()
            assert response["data"]["hosted_tools"]["groups"]["perf_engine"] != initial
            page.locator(".thought-service").click()
            playwright.expect(page.locator("#service")).to_be_visible()
            page.locator("#service-domain").fill("https://api.example.com")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-service-dirty", "true")
            page.keyboard.press("Escape")
            page.locator(".thought-models").click()
            playwright.expect(page.locator("#models")).to_be_visible()
            page.locator("#add-provider").click()
            playwright.expect(page.locator("#provider-dialog")).to_be_visible()
            page.locator("#provider-name").fill("Browser Test")
            page.locator("#provider-model").fill("local-test")
            page.locator("#provider-api-key").fill("test-only-secret")
            page.locator("#save-provider").click()
            playwright.expect(page.locator("#provider-dialog")).to_be_hidden()
            playwright.expect(page.locator("#models")).to_be_visible()
            row = page.locator('.provider-row[data-provider-id="browser-test"]')
            playwright.expect(row).to_be_visible()
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-service-dirty", "true")
            playwright.expect(page.locator("#awareness")).to_have_attribute("data-tools-dirty", "false")
            row.locator('[data-provider-action="activate"]').click()
            playwright.expect(row).to_have_attribute("data-active", "true")
            playwright.expect(page.locator("#active-model")).to_have_text("local-test")
            row.locator('[data-provider-action="edit"]').click()
            playwright.expect(page.locator("#provider-dialog")).to_be_visible()
            assert page.locator("#provider-dialog").evaluate("(node) => node.previousElementSibling.dataset.providerId") == "browser-test"
            playwright.expect(page.locator("#provider-api-key")).to_have_value("********")
            page.keyboard.press("Escape")
            playwright.expect(page.locator("#provider-dialog")).to_be_hidden()
            playwright.expect(page.locator("#models")).to_be_visible()
            playwright.expect(row.locator(".provider-synapse")).to_be_focused()
            old = page.locator('.provider-row[data-provider-id="openai-main"]')
            old.locator('[data-provider-action="edit"]').click()
            page.locator("#delete-provider").click()
            playwright.expect(page.locator("#confirm-dialog")).to_be_visible()
            page.locator("#accept-confirm-dialog").click()
            playwright.expect(page.locator("#provider-dialog")).to_be_hidden()
            playwright.expect(old).to_have_count(0)
            result = page.request.get(awareness_url + "/api/pref").json()["data"]
            assert result["active_provider"] == "browser-test"
            assert len(result["providers"]) == 1
            assert "api_key" not in result["providers"][0]
            page.keyboard.press("Escape")
            page.locator(".thought-agent").click()
            playwright.expect(page.locator("#agent")).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors
        finally:
            browser.close()
