# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import gzip
import hashlib
import io
import re
import subprocess
import zipfile
from dataclasses import replace
from unittest.mock import patch

import pytest

from sidecars.helix import dependencies


def fixture_downloads(system):
    downloads = []
    payloads = {}
    for source in dependencies.downloads(system):
        if source.url.endswith(".zip"):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                for member, path in source.files:
                    archive.writestr(member, path.encode())
                archive.writestr("../outside", b"unexpected")
            content = buffer.getvalue()
        else:
            content = source.files[0][1].encode()
            if source.url.endswith(".gz"):
                content = gzip.compress(content)
        payloads[source.url] = content
        downloads.append(replace(source, sha256=hashlib.sha256(content).hexdigest()))
    return downloads, payloads


@pytest.mark.parametrize(("system", "folder", "suffix"), [("darwin", "macos", ""), ("win32", "windows", ".exe")])
def test_prepare_native_tools_checks_cache_and_launches_only_requested_files(tmp_path, system, folder, suffix):
    sources, payloads = fixture_downloads(system)
    for source in dependencies.downloads(system):
        assert re.fullmatch("[0-9a-f]{64}", source.sha256)
        assert source.url.startswith("https://")
    cache = tmp_path / "cache"
    cache.mkdir()
    cached = cache / sources[0].url.rsplit("/", 1)[1]
    cached.write_bytes(b"corrupt")
    with (
        patch.object(dependencies, "downloads", return_value=sources),
        patch.object(dependencies.urllib.request, "urlopen", side_effect=lambda url, **kw: io.BytesIO(payloads[url])) as get,
        patch.object(dependencies.subprocess, "run") as run,
    ):
        dependencies.prepare(system, tmp_path / "requires", cache)
        root = tmp_path / "requires" / folder
        assert get.call_count == 5
        assert run.call_count == 4
        for name in ("platform-tools/adb", "k6/k6", "ffmpeg/bin/ffmpeg", "ffmpeg/bin/ffprobe"):
            binary = root / (name + suffix)
            assert binary.read_bytes() == (name + suffix).encode()
            if system == "darwin" and dependencies.sys.platform != "win32":
                assert binary.stat().st_mode & 0o111 == 0o111
        assert (root / "ffmpeg/LICENSE").is_file()
        assert not list(tmp_path.rglob("outside"))
        with pytest.raises(FileExistsError):
            dependencies.prepare(system, tmp_path / "requires", cache)
        dependencies.prepare(system, tmp_path / "fresh", cache)
        assert get.call_count == 5


def test_failed_digest_never_executes_or_installs(tmp_path):
    with (
        patch.object(dependencies.urllib.request, "urlopen", return_value=io.BytesIO(b"broken")),
        patch.object(dependencies.subprocess, "run") as run,
        pytest.raises(ValueError, match="SHA-256"),
    ):
        dependencies.prepare("darwin", tmp_path / "requires", tmp_path / "cache")
    run.assert_not_called()
    assert not list((tmp_path / "requires").iterdir())
    assert not list((tmp_path / "cache").iterdir())


def test_failed_tool_check_leaves_no_partial_install(tmp_path):
    sources, payloads = fixture_downloads("win32")
    with (
        patch.object(dependencies, "downloads", return_value=sources),
        patch.object(dependencies.urllib.request, "urlopen", side_effect=lambda url, **kw: io.BytesIO(payloads[url])),
        patch.object(dependencies.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "adb")),
        pytest.raises(subprocess.CalledProcessError),
    ):
        dependencies.prepare("win32", tmp_path / "requires", tmp_path / "cache")
    assert not list((tmp_path / "requires").iterdir())
