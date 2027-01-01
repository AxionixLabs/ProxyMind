# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import asyncio
import base64
import contextlib
import hashlib
import re
import secrets
import ssl
import time
import typing
from dataclasses import dataclass
from urllib.parse import (
    parse_qs,
    urlencode,
    urlsplit,
)

import h11
import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
)

from protocol.client.login_result import completion_page

LoginMethod = typing.Literal["browser", "device"]
_SCOPE = "eidos.connect"
_CLIENT = "terminal"
_DEVICE = "urn:ietf:params:oauth:grant-type:device_code"
_INVALID = "Invalid response from the sign-in server."
_Secret = typing.Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,2048}$", repr=False)]


class CloudAuthError(RuntimeError):
    """仅包含可向终端展示的固定错误，禁止附带远端响应与敏感字段。"""


@dataclass(frozen=True, slots=True, repr=False)
class LoginPrompt:
    """当前登录操作的临时展示信息，取消或结束时应从界面移除。"""

    url: str
    code: str = ""


class Credentials(BaseModel):
    """通过校验的登录凭据，使用请求开始时的时间计算本地到期点。"""

    model_config = ConfigDict(strict=True, frozen=True, hide_input_in_errors=True)
    access_token: _Secret
    refresh_token: _Secret
    expires_at: int


class _LoginMetadata(BaseModel):
    """核对终端登录服务的公开能力，所有请求仍使用用户选定的固定来源。"""

    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    issuer: str
    authorization_endpoint: str
    device_authorization_endpoint: str
    token_endpoint: str
    scopes_supported: list[str]
    code_challenge_methods_supported: list[str]


class _TokenResponse(BaseModel):
    """仅接收当前终端范围的短期令牌。"""

    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    token_type: typing.Literal["Bearer"]
    scope: typing.Literal["eidos.connect"]
    access_token: _Secret
    refresh_token: _Secret
    expires_in: int = Field(gt=0, le=300)


class _DeviceResponse(BaseModel):
    """区分可展示的短码和仅终端持有的轮询凭据。"""

    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    verification_uri: str
    user_code: str = Field(pattern=r"^[A-Z2-9]{4}-[A-Z2-9]{4}$", repr=False)
    device_code: _Secret
    expires_in: int = Field(gt=0, le=600)
    interval: int = Field(gt=0)


class _Failure(BaseModel):
    """只读取标准错误标识。"""

    error: str = Field(strict=True, repr=False)


def normalize_origin(value: str) -> str:
    """只允许受 TLS 保护的 DNS 来源，统一主机大小写和默认端口。"""
    match = re.fullmatch(r"https://([a-zA-Z0-9.-]{1,253})(?::([1-9][0-9]{0,4}))?/?", value)
    if match:
        name, port = match[1].lower(), int(match[2] or 443)
        labels = name.split(".")
        if port <= 65535 and not labels[-1].isdigit() and all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels
        ):
            return "https://" + name + (f":{port}" if port != 443 else "")
    raise CloudAuthError("Enter an HTTPS server address, such as https://agent.example.com:8443.")


@contextlib.asynccontextmanager
async def _client(origin: str) -> typing.AsyncIterator[httpx.AsyncClient]:
    """使用系统 TLS 信任，不允许代理、重定向或原始网络异常带出凭据。"""
    try:
        async with httpx.AsyncClient(
            base_url=normalize_origin(origin), trust_env=False, follow_redirects=False,
            verify=ssl.create_default_context(), timeout=10,
        ) as client:
            yield client
    except (httpx.HTTPError, ssl.SSLError):
        raise CloudAuthError("Cannot reach the sign-in server. Check your network and server address.") from None
    except ValidationError:
        raise CloudAuthError(_INVALID) from None


async def _check_login_service(client: httpx.AsyncClient) -> None:
    """在打开浏览器或申请设备码前确认当前来源提供公开的终端登录服务。"""
    origin = str(client.base_url).rstrip("/")
    response = await client.get("/.well-known/oauth-authorization-server")
    if response.status_code != 200:
        raise CloudAuthError(
            f"Terminal sign-in unavailable at {origin} (HTTP {response.status_code}). "
            "Check the Eidos gateway in Preferences > Service."
        )
    try:
        metadata = _LoginMetadata.model_validate_json(response.content)
    except ValidationError:
        raise CloudAuthError(
            "Invalid terminal sign-in metadata. Check the Eidos gateway in Preferences > Service."
        ) from None
    if (
        metadata.issuer != origin
        or metadata.authorization_endpoint != origin + "/oauth/authorize"
        or metadata.device_authorization_endpoint != origin + "/oauth/device/code"
        or metadata.token_endpoint != origin + "/oauth/token"
        or _SCOPE not in metadata.scopes_supported
        or "S256" not in metadata.code_challenge_methods_supported
    ):
        raise CloudAuthError("Incompatible terminal sign-in service. Check the Eidos gateway in Preferences > Service.")


async def _post(client: httpx.AsyncClient, path: str, **fields: str) -> httpx.Response:
    """发送公共客户端表单，只按状态码及固定的错误标识处理失败。"""
    response = await client.post(path, data={"client_id": _CLIENT, **fields})
    if response.status_code == 429:
        raise CloudAuthError("Too many sign-in attempts. Try again later.")
    if response.status_code not in {200, 400}:
        raise CloudAuthError("Sign-in unavailable. Check the server address and try again.")
    return response


async def _exchange(client: httpx.AsyncClient, grant: str, **fields: str) -> Credentials | _Failure:
    """校验授权响应，设备轮询与刷新只允许处理所属流程的状态。"""
    start = int(time.time())
    reply = await _post(client, "/oauth/token", grant_type=grant, **fields)
    if reply.status_code == 400:
        failure = _Failure.model_validate_json(reply.content)
        if failure.error == "access_denied":
            raise CloudAuthError("Sign-in was declined.")
        if failure.error == "expired_token":
            raise CloudAuthError("The device code expired. Start sign-in again.")
        if ((grant == _DEVICE and failure.error in {"authorization_pending", "slow_down"})
                or (grant == "refresh_token" and failure.error == "invalid_grant")):
            return failure
        raise CloudAuthError("Authorization failed. Start sign-in again.")
    data = _TokenResponse.model_validate_json(reply.content)
    return Credentials(
        access_token=data.access_token, refresh_token=data.refresh_token, expires_at=start + data.expires_in,
    )


async def renew(origin: str, token: str) -> Credentials | None:
    """轮换刷新凭据，只有明确失效的授权需要重新登录。"""
    async with _client(origin) as client:
        result = await _exchange(client, "refresh_token", refresh_token=token)
        return result if isinstance(result, Credentials) else None


async def revoke(origin: str, token: str) -> None:
    """请求撤销此项授权，失败时由宿主保留缓存以便重试。"""
    async with _client(origin) as client:
        reply = await _post(client, "/oauth/revoke", token=token, token_type_hint="refresh_token")
        if reply.status_code != 200:
            raise CloudAuthError("Sign-out failed. Please try again.")


async def _device(client: httpx.AsyncClient, show: typing.Callable[[LoginPrompt], None]) -> Credentials:
    """展示同源验证地址，依据服务器轮询间隔等待批准，限速时增加间隔。"""
    start = time.monotonic()
    reply = await _post(client, "/oauth/device/code", scope=_SCOPE)
    data = _DeviceResponse.model_validate_json(reply.content)
    if reply.status_code != 200 or data.verification_uri != str(client.base_url.join("/device")):
        raise CloudAuthError(_INVALID)
    show(LoginPrompt(data.verification_uri, data.user_code))
    interval = data.interval
    async with asyncio.timeout(data.expires_in - (time.monotonic() - start)):
        while True:
            await asyncio.sleep(interval)
            try:
                result = await _exchange(client, _DEVICE, device_code=data.device_code)
            except httpx.ConnectTimeout:
                interval *= 2
                continue
            if isinstance(result, Credentials):
                return result
            if result.error == "slow_down":
                interval += 5


def _callback(raw: bytes, host: str, state: str) -> str | None:
    """校验临时回环请求，返回授权码或表示明确拒绝的空字符串。"""
    parser = h11.Connection(h11.SERVER)
    parser.receive_data(raw)
    request = parser.next_event()
    if not isinstance(request, h11.Request) or request.method != b"GET":
        return None
    if [v for k, v in request.headers if k == b"host"] != [host.encode("ascii")]:
        return None
    target = urlsplit(request.target.decode("ascii"))
    if target.scheme or target.netloc or target.path != "/auth/callback" or target.fragment:
        return None
    fields = parse_qs(target.query, keep_blank_values=True, max_num_fields=8)
    if fields.get("state") != [state]:
        return None
    codes = fields.get("code", [])
    if "error" in fields:
        return ""
    if len(codes) == 1 and re.fullmatch(r"[A-Za-z0-9_-]{1,2048}", codes[0]):
        return codes[0]
    return None


def _finish(writer: asyncio.StreamWriter, success: bool) -> None:
    """结束回环请求，浏览器只显示结果，不加载外部资源。"""
    body = completion_page(success)
    writer.write(
        b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n"
        b"Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'\r\n"
        b"Referrer-Policy: no-referrer\r\nConnection: close\r\nContent-Length: "
        + str(len(body)).encode("ascii") + b"\r\n\r\n" + body
    )
    writer.close()


async def _browser(
    client: httpx.AsyncClient, show: typing.Callable[[LoginPrompt], None],
    launch: typing.Callable[[str], typing.Awaitable[bool]], save: typing.Callable[[Credentials], None],
) -> None:
    """只监听随机回环端口，使用一次性状态和 S256 证明兑换并保存凭据。"""
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    pending: set[asyncio.StreamWriter] = set()
    accepted: asyncio.Future[tuple[str, asyncio.StreamWriter]] = asyncio.get_running_loop().create_future()

    async def receive(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """忽略无关请求及预连接，只有首个有效回调可以完成登录。"""
        pending.add(writer)
        try:
            async with asyncio.timeout(3):
                raw = await reader.readuntil(b"\r\n\r\n")
            code = _callback(raw, host, state)
            if code is not None and not accepted.done():
                accepted.set_result((code, writer))
                return
            writer.write(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
        except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, h11.ProtocolError, OSError):
            pass
        pending.discard(writer)
        writer.close()

    try:
        server = await asyncio.start_server(receive, "127.0.0.1", 0, limit=8192)
    except OSError:
        raise CloudAuthError("Cannot start browser sign-in. Try signing in with a device code.") from None
    host = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
    redirect = f"http://{host}/auth/callback"
    url = str(client.base_url.join("/oauth/authorize")) + "?" + urlencode({
        "response_type": "code", "client_id": _CLIENT, "scope": _SCOPE, "state": state,
        "redirect_uri": redirect, "code_challenge": challenge, "code_challenge_method": "S256",
    })
    try:
        show(LoginPrompt(url))
        await launch(url)
        code, writer = await accepted
        success = False
        try:
            if not code:
                raise CloudAuthError("Sign-in was declined.")
            result = await _exchange(client, "authorization_code", code=code, redirect_uri=redirect, code_verifier=verifier)
            if not isinstance(result, Credentials):
                raise CloudAuthError(_INVALID)
            save(result)
            success = True
        finally:
            _finish(writer, success)
    finally:
        server.close()
        for writer in pending:
            writer.close()
        await server.wait_closed()


async def authorize(
    origin: str, method: LoginMethod, show: typing.Callable[[LoginPrompt], None],
    launch: typing.Callable[[str], typing.Awaitable[bool]], save: typing.Callable[[Credentials], None],
) -> None:
    """在可取消的登录范围内展示一次提示，保存成功后结束等待。"""
    try:
        async with _client(origin) as client, asyncio.timeout(600):
            await _check_login_service(client)
            if method == "device":
                save(await _device(client, show))
            elif method == "browser":
                await _browser(client, show, launch, save)
            else:
                raise CloudAuthError("Unknown sign-in method.")
    except TimeoutError:
        raise CloudAuthError("Sign-in expired. Please try again.") from None


if __name__ == '__main__':
    pass
