import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from infrastructure.errors import AppError
from tools import runtime_export as export
from tools.runtime_feed import (
    Channel,
    Publisher,
)


@pytest.fixture
def publisher():
    return Publisher("https://download.invalid", Ed25519PrivateKey.generate())


@pytest.fixture
def public():
    records = {}
    with patch.object(export, "read_public", side_effect=records.get):
        yield records


def asset(tmp_path, publisher, component, version="1.0.0", target="darwin-arm64"):
    archive = tmp_path / f"{component}-{version}.zip"
    content = archive.name.encode()
    archive.write_bytes(content)
    channel = Channel(publisher.base, component, target)
    entry = channel.entry(version, len(content), hashlib.sha256(content).hexdigest(),
                          hashlib.sha256(content + b"-manifest").hexdigest())
    return export.prepare(publisher, channel, entry, archive)


@pytest.mark.parametrize("target", ["darwin-arm64", "win32-x64"])
@pytest.mark.parametrize("components", [("helix", "cua"), ("kernel", "sky", "rg")])
def test_export_includes_only_exact_r2_keys_and_validated_archives(tmp_path, publisher, public, target, components):
    assets = tuple(asset(tmp_path, publisher, name, target=target) for name in components)
    root = export.export(tmp_path / "r2", publisher, assets)
    expected = set()
    for item in assets:
        entry = item.entry
        prefix = root / item.channel.component / target
        stable = prefix / "stable.signed.json"
        directory = prefix / entry.version
        archive = directory / (entry.sha256 + ".zip")
        binding = directory / "version.json"
        expected.update((stable, archive, binding))
        assert publisher.authenticate(item.channel, stable.read_bytes()).catalog.releases == (entry,)
        assert json.loads(binding.read_bytes()) == {"sha256": entry.sha256}
        assert hashlib.sha256(archive.read_bytes()).hexdigest() == entry.sha256
        assert archive.relative_to(root).as_posix() == entry.url.removeprefix(publisher.base + "/")
    assert {path for path in root.rglob("*") if path.is_file()} == expected


@pytest.mark.parametrize("problem", ["concurrent", "corrupt", "binding", "signature", "wrong-platform", "duplicate"])
def test_bad_second_component_cannot_expose_partial_batch(tmp_path, publisher, public, problem):
    first = asset(tmp_path, publisher, "helix")
    second = asset(tmp_path, publisher, "cua")
    root = tmp_path / "r2"
    good = export.export(root, publisher, (first,))
    if problem == "concurrent":
        public[second.channel.url] = second.signed
    elif problem == "corrupt":
        second.archive.write_bytes(b"x" * second.entry.bytes)
    elif problem == "binding":
        public[second.channel.directory + "/1.0.0/version.json"] = b'{"sha256":"other"}'
    elif problem == "signature":
        second = replace(second, signed=first.signed)
    elif problem == "wrong-platform":
        second = asset(tmp_path, publisher, "cua", target="win32-x64")
    else:
        second = first
    with pytest.raises(ValueError):
        export.export(root, publisher, (first, second))
    assert list(root.iterdir()) == [good]
    assert (good / first.channel.key).read_bytes() == first.signed


def test_export_authenticates_previous_and_preserves_rollback(tmp_path, publisher, public):
    old = asset(tmp_path, publisher, "sky")
    public[old.channel.url] = old.signed
    new = asset(tmp_path, publisher, "sky", "1.1.0")
    assert new.sequence > old.sequence
    assert publisher.authenticate(new.channel, new.signed).catalog.releases == (new.entry, old.entry)
    public[old.channel.url] = new.signed
    with pytest.raises(ValueError, match="regression"):
        asset(tmp_path, publisher, "sky")
    wrong = Publisher(publisher.base, Ed25519PrivateKey.generate())
    with pytest.raises(ValueError, match="signature"):
        asset(tmp_path, wrong, "sky", "1.2.0")


def test_signing_identity_is_stable_per_platform_and_never_silently_replaced(tmp_path, public):
    with patch.object(Path, "home", return_value=tmp_path):
        first = export.local_publisher("darwin", {})
        assert first.public_key == export.local_publisher("darwin", {}).public_key
        assert first.public_key != export.local_publisher("win32", {}).public_key
        folder = tmp_path / ".config/agent-client/releases/darwin-arm64"
        private = folder / "signing.pem"
        if os.name == "posix":
            assert private.stat().st_mode & 0o077 == 0
        private.unlink()
        with pytest.raises(AppError, match="不完整"):
            export.local_publisher("darwin", {})
        (folder / "signing.pub").unlink()
        public[Channel(export.BASE, "cua", "darwin-arm64").url] = b"previous"
        with pytest.raises(AppError, match="已有线上"):
            export.local_publisher("darwin", {})
        assert not private.exists()


@pytest.mark.parametrize("status", [301, 403, 404, 500, 200])
def test_public_read_only_treats_explicit_not_found_as_absent(status):
    response = httpx.Response(status, content=b"x" * 65537)
    with patch.object(export.httpx, "stream") as stream:
        stream.return_value.__enter__.return_value = response
        if status == 404:
            assert export.read_public("https://download.invalid/test") is None
        else:
            with pytest.raises(AppError):
                export.read_public("https://download.invalid/test")
        assert stream.call_args.args[0] == "GET"
        assert not stream.call_args.kwargs["follow_redirects"]
