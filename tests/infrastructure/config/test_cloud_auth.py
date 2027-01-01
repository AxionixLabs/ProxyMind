# -*- coding: utf-8 -*-

import asyncio
import base64
import hashlib
import os
import stat
from pathlib import Path
from unittest import mock
from urllib.parse import (
    parse_qs,
    urlsplit,
)

import httpx
import pytest

from infrastructure.config.cloud_auth import CloudAuth
from protocol.client.cloud_auth import (
    CloudAuthError,
    LoginPrompt,
    normalize_origin,
)

ORIGIN = "https://agent.example.test:8443"
METADATA = {
    "issuer": ORIGIN, "authorization_endpoint": ORIGIN + "/oauth/authorize",
    "device_authorization_endpoint": ORIGIN + "/oauth/device/code",
    "token_endpoint": ORIGIN + "/oauth/token", "scopes_supported": ["eidos.connect"],
    "code_challenge_methods_supported": ["S256"],
}
DEVICE = {
    "verification_uri": ORIGIN + "/device", "device_code": "private-device-code",
    "user_code": "ABCD-2345", "interval": 5, "expires_in": 600,
}
TOKENS = {
    "access_token": "private-access", "refresh_token": "private-refresh", "token_type": "Bearer",
    "scope": "eidos.connect", "expires_in": 300,
}


@pytest.fixture
def auth(tmp_path: Path) -> CloudAuth:
    return CloudAuth(tmp_path / "auth")


@pytest.fixture
def discovery():
    original = httpx.AsyncClient.get
    response = mock.AsyncMock(return_value=httpx.Response(200, json=METADATA))

    async def get(client, url, **kwargs):
        if isinstance(url, str) and url.startswith("http://127.0.0.1:"):
            return await original(client, url, **kwargs)
        assert url == "/.well-known/oauth-authorization-server"
        assert str(client.base_url).rstrip("/") == ORIGIN and not client.follow_redirects
        return await response()

    with mock.patch.object(httpx.AsyncClient, "get", get):
        yield response


@pytest.fixture
def post(discovery):
    with mock.patch.object(httpx.AsyncClient, "post", autospec=True) as sender:
        yield sender


@pytest.mark.parametrize("invalid", [
    "http://agent.test", "https://127.0.0.1", "https://agent.test/path", "https://agent.test?",
    "https://secret@agent.test", "https://bad..test", "https://agent.test:65536", "https://agent.test\n",
])
def test_only_accept_https_dns_sources(invalid):
    assert normalize_origin("https://HOST.test:443/") == "https://host.test"
    with pytest.raises(CloudAuthError) as error:
        normalize_origin(invalid)
    assert "secret" not in str(error.value)


@pytest.mark.anyio
@pytest.mark.parametrize("method", ["browser", "device"])
@pytest.mark.parametrize("response", [
    httpx.Response(401, json={"details": {"code": "authentication_required", "message": "private-message"}}),
    httpx.Response(302, headers={"Location": "https://private-redirect.test"}),
    httpx.Response(200, text="private-html"),
    httpx.Response(200, json=METADATA | {"issuer": "https://private-issuer.test"}),
    httpx.Response(200, json=METADATA | {"authorization_endpoint": "https://private-authorize.test"}),
    httpx.Response(200, json=METADATA | {"code_challenge_methods_supported": []}),
])
async def test_unavailable_gateway_never_launches_or_waits_for_login(auth, discovery, post, method, response):
    discovery.return_value = response
    prompt = mock.Mock()
    with mock.patch("infrastructure.config.cloud_auth.open_browser_url") as launch:
        with pytest.raises(CloudAuthError, match="Eidos gateway") as failure:
            await auth.login(ORIGIN, method, prompt)
    if response.status_code == 401:
        assert "HTTP 401" in str(failure.value)
    assert "private-" not in str(failure.value)
    discovery.assert_awaited_once()
    launch.assert_not_awaited()
    prompt.assert_not_called()
    post.assert_not_awaited()
    assert await auth.token(ORIGIN) is None


@pytest.mark.anyio
@pytest.mark.parametrize("approve", [True, False])
async def test_browser_one_shot_loopback_and_pkce(auth, post, approve):
    prompt: asyncio.Queue[LoginPrompt] = asyncio.Queue()
    post.return_value = httpx.Response(200, json=TOKENS)
    with mock.patch("infrastructure.config.cloud_auth.open_browser_url", return_value=False) as launch:
        async with asyncio.timeout(6), httpx.AsyncClient(trust_env=False) as browser:
            login = asyncio.create_task(auth.login(ORIGIN, "browser", prompt.put_nowait))
            item = await prompt.get()
            launch.assert_awaited_once_with(item.url)
            assert not item.code and item.url.startswith(ORIGIN + "/oauth/authorize?")
            fields = parse_qs(urlsplit(item.url).query)
            assert fields["code_challenge_method"] == ["S256"]
            assert fields["client_id"] == ["terminal"] and fields["scope"] == ["eidos.connect"]
            callback, = fields["redirect_uri"]
            state, = fields["state"]
            assert callback.startswith("http://127.0.0.1:") and callback.endswith("/auth/callback")
            query = {"state": state, "code": "private-code"}
            for bad in ("other", [state, state]):
                assert (await browser.get(callback, params=query | {"state": bad})).status_code == 400
            assert (await browser.get(callback, params=query, headers={"Host": "other.test"})).status_code == 400
            post.assert_not_called()
            if not approve:
                query = {"state": state, "error": "access_denied"}
            response = await browser.get(callback, params=query)
            assert "private-" not in response.text
            assert "<script" not in response.text and "<link" not in response.text
            assert '<svg class="wave"' in response.text
            assert "href=" not in response.text and "src=" not in response.text
            assert "default-src 'none'" in response.headers["content-security-policy"]
            assert response.headers["referrer-policy"] == "no-referrer"
            assert ('class="complete"' in response.text) == approve
            assert ('class="failed"' in response.text) != approve
            assert 'role="status"' in response.text and "prefers-reduced-motion" in response.text
            assert response.headers["cache-control"] == "no-store"
            if not approve:
                with pytest.raises(CloudAuthError, match="declined"):
                    await login
                assert await auth.token(ORIGIN) is None
                post.assert_not_called()
                return
            await login
            assert "Signed in" in response.text
            assert await auth.token(ORIGIN) == TOKENS["access_token"]
            assert post.await_count == 1
            client, endpoint = post.await_args.args
            assert str(client.base_url).rstrip("/") == ORIGIN and not client.follow_redirects
            assert endpoint == "/oauth/token"
            form = post.await_args.kwargs["data"]
            assert form["grant_type"] == "authorization_code"
            assert form["redirect_uri"] == callback and form["code"] == query["code"]
            challenge = hashlib.sha256(form["code_verifier"].encode()).digest()
            assert base64.urlsafe_b64encode(challenge).decode().rstrip("=") == fields["code_challenge"][0]
            with pytest.raises(httpx.ConnectError):
                await browser.get(callback)


@pytest.mark.anyio
async def test_cancel_closes_listener_and_releases_lease(auth, post):
    prompt: asyncio.Queue[LoginPrompt] = asyncio.Queue()
    with mock.patch("infrastructure.config.cloud_auth.open_browser_url", return_value=True):
        async with asyncio.timeout(5):
            login = asyncio.create_task(auth.login(ORIGIN, "browser", prompt.put_nowait))
            event = await prompt.get()
            url, = parse_qs(urlsplit(event.url).query)["redirect_uri"]
            login.cancel()
            with pytest.raises(asyncio.CancelledError):
                await login
            async with httpx.AsyncClient(trust_env=False) as client:
                with pytest.raises(httpx.ConnectError):
                    await client.get(url)
            assert await auth.token(ORIGIN) is None
            post.assert_not_called()


@pytest.mark.anyio
async def test_device_backoff_cache_isolation_and_logout(auth, post):
    prompts = []
    post.side_effect = [
        httpx.Response(200, json=DEVICE),
        httpx.Response(400, json={"error": "authorization_pending"}),
        httpx.Response(400, json={"error": "slow_down"}),
        httpx.ConnectTimeout("private-error"),
        httpx.Response(200, json=TOKENS),
        httpx.Response(503),
        httpx.Response(200),
    ]
    with mock.patch("asyncio.sleep") as delay:
        await auth.login(ORIGIN, "device", prompts.append)
        assert [event.args[0] for event in delay.await_args_list] == [5, 5, 10, 20]
    assert prompts == [LoginPrompt(ORIGIN + "/device", DEVICE["user_code"])]
    assert "private-" not in repr(prompts)
    assert post.await_args.kwargs["data"]["device_code"] == DEVICE["device_code"]
    assert await CloudAuth(auth.directory).token(ORIGIN + "/") == TOKENS["access_token"]
    assert await auth.token(ORIGIN.replace(":8443", "")) is None
    cache, = auth.directory.glob("*.json")
    if os.name != "nt":
        assert stat.S_IMODE(auth.directory.stat().st_mode) == 0o700
        assert stat.S_IMODE(cache.stat().st_mode) == 0o600
    with pytest.raises(CloudAuthError):
        await auth.logout(ORIGIN)
    assert cache.is_file()
    await auth.logout(ORIGIN)
    assert post.await_args.args[-1] == "/oauth/revoke"
    assert post.await_args.kwargs["data"]["token"] == "private-refresh"
    assert not cache.exists() and await auth.token(ORIGIN) is None


@pytest.mark.anyio
@pytest.mark.parametrize("response", [
    httpx.Response(302, headers={"Location": "https://other.test"}),
    httpx.Response(400, json={"error": "access_denied"}),
    httpx.Response(400, json={"error": "expired_token"}),
    httpx.Response(400, json={"error": "private-untrusted"}),
    httpx.Response(200, json=TOKENS | {"expires_in": True}),
    httpx.Response(200, json=TOKENS | {"scope": "other"}),
    httpx.Response(200, json=TOKENS | {"access_token": "private-\r\nbad"}),
    httpx.Response(200, text="private-invalid"),
])
async def test_failed_sign_in_never_caches_or_echoes(response, auth, post):
    post.side_effect = [httpx.Response(200, json=DEVICE), response]
    with mock.patch("asyncio.sleep"), pytest.raises(CloudAuthError) as error:
        await auth.login(ORIGIN, "device", mock.Mock())
    assert "private-" not in str(error.value)
    assert await auth.token(ORIGIN) is None


@pytest.mark.anyio
async def test_untrusted_verification_url_never_shown(auth, post):
    post.return_value = httpx.Response(200, json=DEVICE | {"verification_uri": "https://other.test/device"})
    prompt = mock.Mock()
    with pytest.raises(CloudAuthError):
        await auth.login(ORIGIN, "device", prompt)
    prompt.assert_not_called()


@pytest.mark.anyio
async def test_refresh_rotation_once_across_concurrent_terminals(auth, post):
    second = CloudAuth(auth.directory)
    post.side_effect = [
        httpx.Response(200, json=DEVICE),
        httpx.Response(200, json=TOKENS | {"expires_in": 20}),
        httpx.Response(200, json=TOKENS | {"access_token": "fresh", "refresh_token": "rotated"}),
        httpx.Response(400, json={"error": "invalid_grant"}),
    ]
    with mock.patch("asyncio.sleep"):
        await auth.login(ORIGIN, "device", mock.Mock())
    assert await asyncio.gather(auth.token(ORIGIN), second.token(ORIGIN)) == ["fresh", "fresh"]
    assert await auth.token(ORIGIN, rejected="private-access") == "fresh"
    assert post.await_count == 3
    assert post.await_args.kwargs["data"]["refresh_token"] == "private-refresh"
    assert await second.token(ORIGIN, rejected="fresh") is None
    assert post.await_args.kwargs["data"]["refresh_token"] == "rotated"
    assert not list(auth.directory.glob("*.json"))
