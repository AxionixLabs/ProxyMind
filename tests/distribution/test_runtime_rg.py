# -*- coding: utf-8 -*-

import hashlib
import io
import os
import stat
import tarfile
import zipfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from tools import runtime_rg as rg


def _distribution(ops: str) -> tuple[rg.Asset, bytes]:
    asset = rg.ASSETS[ops]
    program = asset.target.encode()
    entries = {f"{asset.root}/{name}": name.encode() for name in rg.NOTICES}
    entries[f"{asset.root}/{asset.executable}"] = program
    entries[f"{asset.root}/complete/unused"] = b"not an executable"
    entries["../../unexpected"] = b"outside"
    data = io.BytesIO()
    if ops == "win32":
        with zipfile.ZipFile(data, "w") as package:
            for name, body in entries.items():
                package.writestr(name, body)
    else:
        with tarfile.open(fileobj=data, mode="w:gz") as package:
            for name, body in entries.items():
                member = tarfile.TarInfo(name)
                member.size = len(body)
                package.addfile(member, io.BytesIO(body))
    raw = data.getvalue()
    return replace(
        asset, size=len(raw), sha256=hashlib.sha256(raw).hexdigest(),
        executable_sha256=hashlib.sha256(program).hexdigest(),
    ), raw


@pytest.mark.parametrize(("ops", "name"), [("darwin", "rg"), ("win32", "rg.exe")])
def test_explicit_archive_only_stages_pinned_program_and_separate_notices(tmp_path: Path, ops: str, name: str):
    asset, body = _distribution(ops)
    archive = tmp_path / asset.filename
    archive.write_bytes(body)
    out = tmp_path / "stage"
    with patch.dict(rg.ASSETS, {ops: asset}), patch.object(rg.httpx, "stream") as network:
        folder = rg.prepare(ops, out, str(archive))
        assert list(folder.iterdir()) == [folder / name]
        assert (folder / name).read_bytes() == asset.target.encode()
        if ops == "darwin" and os.name != "nt":
            assert stat.S_IMODE((folder / name).stat().st_mode) == 0o755
        assert {file.name for file in (out / "licenses").iterdir()} == set(rg.NOTICES)
        assert (out / "licenses/UNLICENSE").read_bytes() == b"UNLICENSE"
        assert not (tmp_path / "unexpected").exists()
        archive.write_bytes(body[:-1] + b"!")
        with pytest.raises(ValueError, match="RG_ARCHIVE"):
            rg.prepare(ops, tmp_path / "bad", str(archive))
        network.assert_not_called()


def test_verified_download_follows_only_https_release_assets_and_repairs_cache(tmp_path: Path):
    asset, body = _distribution("win32")
    cache = tmp_path / "cache"
    cache.mkdir()
    cached = cache / asset.filename
    cached.write_bytes(b"stale")

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if request.url.host == "github.com":
            assert str(request.url) == f"{rg.ORIGIN}/15.2.0/{asset.filename}"
            return httpx.Response(302, headers={"location": "https://release-assets.githubusercontent.com/asset"})
        assert request.url.host == "release-assets.githubusercontent.com"
        return httpx.Response(200, stream=httpx.ByteStream(body))

    with (
        patch.dict(rg.ASSETS, {"win32": asset}),
        patch.object(rg, "CACHE", cache),
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
        patch.object(rg.httpx, "stream", side_effect=client.stream) as network,
    ):
        rg.prepare("win32", tmp_path / "one", None)
        assert list(cache.iterdir()) == [cached]
        assert cached.read_bytes() == body
        rg.prepare("win32", tmp_path / "two", None)
        assert network.call_count == 2


@pytest.mark.parametrize("failure", ["oversized", "tampered", "downgrade", "untrusted", "http-error"])
def test_bad_response_never_replaces_cache(tmp_path: Path, failure: str):
    asset, body = _distribution("darwin")
    cached = tmp_path / asset.filename
    cached.write_bytes(b"prior")
    out = tmp_path / "stage"

    def respond(request: httpx.Request) -> httpx.Response:
        if failure == "downgrade":
            return httpx.Response(302, headers={"location": "http://github.com/asset"})
        if failure == "untrusted":
            return httpx.Response(302, headers={"location": "https://download.invalid/asset"})
        if failure == "http-error":
            return httpx.Response(503)
        data = body + b"!" if failure == "oversized" else b"x" * asset.size
        return httpx.Response(200, stream=httpx.ByteStream(data))

    with (
        patch.dict(rg.ASSETS, {"darwin": asset}),
        patch.object(rg, "CACHE", tmp_path),
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
        patch.object(rg.httpx, "stream", side_effect=client.stream) as network,
        pytest.raises(ValueError),
    ):
        rg.prepare("darwin", out, None)
    network.assert_called_once()
    assert cached.read_bytes() == b"prior"
    assert not out.exists()


def test_invalid_target_or_wrong_program_never_downloads(tmp_path: Path):
    asset, body = _distribution("win32")
    archive = tmp_path / asset.filename
    archive.write_bytes(body)
    out = tmp_path / "stage"
    wrong = replace(asset, executable_sha256=rg.ASSETS["darwin"].executable_sha256)
    with patch.dict(rg.ASSETS, {"win32": wrong}), patch.object(rg.httpx, "stream") as network:
        with pytest.raises(ValueError, match="darwin or win32"):
            rg.prepare("linux", out, None)
        with pytest.raises(ValueError, match="absolute"):
            rg.prepare("win32", out, "relative.zip")
        with pytest.raises(ValueError, match="executable"):
            rg.prepare("win32", out, str(archive))
        network.assert_not_called()
    assert not out.exists()
