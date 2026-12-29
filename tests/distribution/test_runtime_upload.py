import contextlib
import hashlib
import io
import os
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
import pytest
from botocore.awsrequest import AWSResponse
from botocore.httpsession import URLLib3Session
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from urllib3.response import HTTPResponse

import build
from infrastructure.errors import AppError
from tools import (
    runtime_export,
    runtime_release,
    runtime_upload,
)
from tools.runtime_feed import (
    TARGETS,
    Channel,
    Publisher,
)

BASE = "https://download.invalid/test"
ACCOUNT = "a" * 32
CONFIG = f"""RUNTIME_R2_AUTO_UPLOAD=true
RUNTIME_R2_ACCOUNT_ID={ACCOUNT}
RUNTIME_R2_BUCKET=test-bucket
RUNTIME_R2_ACCESS_KEY_ID=test-access-id
RUNTIME_R2_SECRET_ACCESS_KEY=test-only-secret
"""


class Storage:
    """在 SDK 完成请求签名后截获传输，公开域名从同一组模拟对象读回。"""

    def __init__(self):
        self.objects = {}
        self.writes = []
        self.events = []
        self.fail = ""

    def send(self, request):
        assert request.url.startswith(f"https://{ACCOUNT}.r2.cloudflarestorage.com/test-bucket/")
        assert b"Credential=test-access-id/" in request.headers["Authorization"]
        key = urlsplit(request.url).path.split("/", 2)[2]
        current = self.objects.get(key)
        etag = '"' + hashlib.sha256(current or b"").hexdigest() + '"'

        def respond(code, data):
            return AWSResponse(request.url, code, {"ETag": etag}, HTTPResponse(
                body=io.BytesIO(data), preload_content=False,
            ))

        if self.fail == "credentials":
            return respond(403, b"<Error><Code>AccessDenied</Code><Message>test-only-secret</Message></Error>")
        if request.method == "GET":
            if current is None:
                return respond(404, b"<Error><Code>NoSuchKey</Code></Error>")
            return respond(200, current)
        assert request.method == "PUT"
        assert key.startswith(("test/helix/", "test/cua/"))
        stable = key.endswith("stable.signed.json")
        if key.endswith(".json"):
            assert request.headers["Cache-Control"] == b"no-store"
        if stable and current is not None:
            assert request.headers["If-Match"] == etag.encode()
        else:
            assert request.headers["If-None-Match"] == b"*"
        if (current is not None and not stable) or (stable and self.fail == "concurrent"):
            return respond(412, b"<Error><Code>PreconditionFailed</Code></Error>")
        body = request.body
        self.objects[key] = body if isinstance(body, bytes) else body.read()
        self.writes.append(key)
        self.events.append(("write", key))
        return respond(200, b"")

    def download(self, method, url, **kwargs):
        assert method == "GET" and url.startswith(BASE + "/")
        assert kwargs["follow_redirects"] is False
        assert "authorization" not in httpx.Headers(kwargs["headers"])
        key = urlsplit(url).path.lstrip("/")
        self.events.append(("read", key))
        data = self.objects.get(key)
        if data is not None and "/cua/" in key:
            if key.endswith(".zip") and self.fail == "corrupt":
                data = b"x" * len(data)
            if key.endswith(".zip") and self.fail == "short":
                data = data[:-1]
            if key.endswith("version.json") and self.fail == "binding":
                data = b'{"sha256":"wrong"}'
            if key.endswith("stable.signed.json") and self.fail == "stale":
                data = None
        return contextlib.nullcontext(httpx.Response(404 if data is None else 200, content=data or b""))


@pytest.fixture
def storage(tmp_path):
    store = Storage()
    (tmp_path / ".env").write_text(CONFIG, encoding="utf-8")
    publisher = Publisher(BASE, Ed25519PrivateKey.generate())
    with (
        patch.object(runtime_release, "ROOT", tmp_path),
        patch.object(runtime_release, "OUTPUT", tmp_path / "artifacts/runtimes"),
        patch.object(runtime_export, "local_publisher", return_value=publisher),
        patch.object(URLLib3Session, "send", side_effect=store.send),
        patch.object(httpx, "stream", side_effect=store.download),
    ):
        yield store


def make_archive(target, *args):
    runtime = target.folder / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "member.bin").write_bytes(target.name.encode())
    runtime_release.package(target, target.folder)
    return read_archive(target, target.folder)


def read_archive(target, folder):
    return runtime_release.Artifact.model_validate_json((folder / "artifact.json").read_bytes())


def run_batch(station="darwin", args=()):
    with (
        patch.object(runtime_release, "sys", SimpleNamespace(platform=station)),
        patch.object(runtime_release.platform, "machine", return_value="arm64" if station == "darwin" else "AMD64"),
        patch.object(runtime_release, "build", side_effect=make_archive) as compile_component,
        patch.object(runtime_release, "validate", side_effect=read_archive) as validate,
    ):
        build.main(["runtimes", *args])
        assert compile_component.call_count == (0 if args else 2)
        assert validate.call_count == (2 if args else 0)


@pytest.mark.parametrize("station", ["darwin", "win32"])
def test_signed_upload_then_offline_reuse(storage, tmp_path, station, capsys):
    run_batch(station)
    batch, = (tmp_path / "artifacts/r2").iterdir()
    assert storage.objects == {p.relative_to(batch).as_posix(): p.read_bytes() for p in batch.rglob("*") if p.is_file()}
    assert len(storage.writes) == 6
    stable = [Channel(BASE, name, TARGETS[station]).key for name in ("helix", "cua")]
    assert storage.writes[-2:] == stable
    for key in storage.writes[:4]:
        assert storage.events.index(("read", key), storage.events.index(("write", key))) < storage.events.index(("write", stable[0]))
    for key in stable:
        assert storage.events.index(("write", key)) < max(i for i, event in enumerate(storage.events) if event == ("read", key))
    run_batch(station, ("--retry-upload",))
    assert storage.writes[6:] == stable
    assert "test-only-secret" not in capsys.readouterr().out


@pytest.mark.parametrize("failure", ["corrupt", "short", "binding", "credentials", "concurrent"])
def test_upload_failure_protects_stable_and_preserves_batch(storage, tmp_path, failure):
    storage.fail = failure
    with pytest.raises(AppError) as caught:
        run_batch()
    assert "test-only-secret" not in str(caught.value)
    assert not any(key.endswith("stable.signed.json") for key in storage.writes)
    assert len(list((tmp_path / "artifacts/r2").rglob("*.zip"))) == 2
    storage.fail = ""
    run_batch(args=("--retry-upload",))
    assert len(storage.objects) == 6


def test_public_confirmation_failure_is_not_reported_as_success(storage):
    storage.fail = "stale"
    with pytest.raises(AppError, match="公开读回"):
        run_batch()


@pytest.mark.parametrize("value", [None, "false"])
def test_disabled_without_local_opt_in(storage, tmp_path, value):
    path = tmp_path / ".env"
    if value is None:
        path.unlink()
    else:
        path.write_text("RUNTIME_R2_AUTO_UPLOAD=false\n", encoding="utf-8")
    with patch.object(runtime_upload, "get_session") as session:
        run_batch()
        with pytest.raises(AppError, match="AUTO_UPLOAD"):
            run_batch(args=("--retry-upload",))
        session.assert_not_called()


def test_manual_export_never_opens_credentials(storage):
    run_batch()
    with patch.object(runtime_upload, "read_config") as read:
        run_batch(args=("--export-only",))
        read.assert_not_called()
    assert len(storage.writes) == 6


@pytest.mark.parametrize("name", ["helix", "cua"])
def test_individual_build_ignores_local_upload_switch(storage, name):
    with (
        patch.object(runtime_release, "sys", SimpleNamespace(platform="darwin")),
        patch.object(runtime_release.platform, "machine", return_value="arm64"),
        patch.object(runtime_release, "build", side_effect=make_archive),
        patch.object(runtime_upload, "read_config") as read,
    ):
        build.main([name])
        with pytest.raises(SystemExit):
            build.main([name, "--retry-upload"])
        read.assert_not_called()
    assert not storage.writes


def test_failed_second_build_never_uploads_first_component(storage):
    def compile_one(target, *args):
        if target.name == "cua":
            raise ValueError("second build failed")
        return make_archive(target)

    with (
        patch.object(runtime_release, "sys", SimpleNamespace(platform="darwin")),
        patch.object(runtime_release.platform, "machine", return_value="arm64"),
        patch.object(runtime_release, "build", side_effect=compile_one),
        patch.object(runtime_upload, "get_session") as session,
        pytest.raises(AppError, match="second build failed"),
    ):
        build.main(["runtimes"])
    session.assert_not_called()
    assert not storage.writes


@pytest.mark.parametrize("key", ["ACCOUNT_ID", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "AUTO_UPLOAD"])
def test_invalid_config_stops_before_build(storage, tmp_path, key):
    path = tmp_path / ".env"
    path.write_text(CONFIG + f"RUNTIME_R2_{key}=\n", encoding="utf-8")
    with pytest.raises(AppError, match=key):
        run_batch()
    assert not (tmp_path / "artifacts").exists()
    assert not storage.events


def test_file_values_are_not_exported_or_interpolated(tmp_path):
    path = tmp_path / ".env"
    path.write_text(CONFIG.replace("test-only-secret", "'literal-${HOME}'"), encoding="utf-8")
    before = dict(os.environ)
    config = runtime_upload.read_config(path)
    assert config.secret_key == "literal-${HOME}"
    assert "test-access-id" not in repr(config)
    assert before == dict(os.environ)
