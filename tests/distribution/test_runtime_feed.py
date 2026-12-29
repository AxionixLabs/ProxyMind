# -*- coding: utf-8 -*-

import base64
import json
from unittest.mock import (
    Mock,
    patch,
)

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import runtime_feed as feed
from tools import runtime_storage as storage

BASE = "https://download.invalid/runtimes"


@pytest.fixture
def publisher():
    return feed.Publisher(BASE, Ed25519PrivateKey.generate())


@pytest.mark.parametrize("component", ["kernel", "sky", "helix", "cua", "rg"])
@pytest.mark.parametrize("target", ["darwin-arm64", "win32-x64"])
def test_release_order_renewal_and_rollback(component, target, publisher):
    channel = feed.Channel(BASE, component, target)
    older = channel.entry("0.9.0", 1, "a" * 64, "b" * 64)
    latest = channel.entry("0.10.0", 1, "c" * 64, "d" * 64)
    first = publisher.authenticate(channel, publisher.issue(channel, older, None))
    second = publisher.authenticate(channel, publisher.issue(channel, latest, first))
    renewal = publisher.authenticate(channel, publisher.issue(channel, latest, second))
    assert first.sequence < second.sequence < renewal.sequence
    assert renewal.catalog.releases == second.catalog.releases == (latest, older)
    with pytest.raises(ValueError, match="regression"):
        publisher.issue(channel, older, renewal)
    with pytest.raises(ValueError, match="Immutable"):
        publisher.issue(channel, latest.model_copy(update={"bytes": 2}), second)
    with pytest.raises(ValueError, match="asset"):
        publisher.issue(channel, latest.model_copy(update={"url": "https://untrusted.invalid"}), first)


def test_authentication_rejects_tampering_wrong_key_target_and_component(publisher):
    channel = feed.Channel(BASE, "sky", "win32-x64")
    item = channel.entry("1.0.0", 123, "a" * 64, "b" * 64)
    raw = publisher.issue(channel, item, None)
    envelope = json.loads(raw)
    envelope["payload"] = base64.b64encode(b"not JSON").decode()
    with pytest.raises(ValueError, match="signature"):
        publisher.authenticate(channel, json.dumps(envelope).encode())
    with pytest.raises(ValueError, match="signature"):
        feed.Publisher(BASE, Ed25519PrivateKey.generate()).authenticate(channel, raw)
    for other in (feed.Channel(BASE, "cua", "win32-x64"), feed.Channel(BASE, "sky", "darwin-arm64")):
        with pytest.raises(ValueError, match="scope"):
            publisher.authenticate(other, raw)
    with pytest.raises(ValueError, match="Oversized"):
        publisher.authenticate(channel, raw + b" " * 65536)


def test_production_key_must_match_trusted_public_key(publisher, tmp_path):
    pem = publisher.key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    )
    path = tmp_path / "test.pem"
    path.write_bytes(pem)
    env = {"PUBLIC_RUNTIME_BASE_URL": BASE, "PUBLIC_RUNTIME_PUBLIC_KEY": publisher.public_key}
    with pytest.raises(ValueError):
        feed.Publisher.production(env)
    for source in ({"PUBLIC_RUNTIME_SIGNING_PEM": pem.decode()}, {"PUBLIC_RUNTIME_SIGNING_KEY": str(path)}):
        assert feed.Publisher.production({**env, **source}).public_key == publisher.public_key
        with pytest.raises(ValueError, match="mismatch"):
            feed.Publisher.production({**env, **source, "PUBLIC_RUNTIME_PUBLIC_KEY": "wrong"})


@pytest.mark.parametrize("age", [1, 70, 100])
def test_only_authenticated_feeds_near_expiry_are_renewed(publisher, age):
    channel = feed.Channel(BASE, "sky", "darwin-arm64")
    entry = channel.entry("1.0.0", 4, "e" * 64, "d" * 64)
    bucket = Mock()
    with patch.object(feed.time, "time", return_value=1600000000):
        raw = publisher.issue(channel, entry, None)
    bucket.read_document.return_value = raw
    bucket.revision.side_effect = lambda key: "current" if key.startswith("runtimes/sky/darwin-arm64/") else None
    with (
        patch.object(storage.time, "time", return_value=1600000000 + age * 86400),
        patch.object(storage, "switch") as switch,
        patch.object(storage, "verify_public") as verify,
    ):
        storage.renew(bucket, publisher)
        if age == 1:
            switch.assert_not_called()
            verify.assert_not_called()
        else:
            verify.assert_called_once_with(entry)
            switch.assert_called_once()
            assert switch.call_args.args[:3] == (bucket, channel, "current")
            old = publisher.authenticate(channel, raw)
            new = publisher.authenticate(channel, switch.call_args.args[-1])
            assert new.catalog == old.catalog and new.sequence > old.sequence and new.expiresAt > old.expiresAt
        bucket.read_document.return_value = b'{"payload":"AA==","signature":"AA=="}'
        switch.reset_mock()
        with pytest.raises(ValueError, match="signature"):
            storage.renew(bucket, publisher)
        switch.assert_not_called()


def test_no_private_service_build_or_private_bucket_can_be_published(publisher):
    channel = feed.Channel(BASE, "helix", "darwin-arm64")
    with pytest.raises(ValueError, match="predates"):
        publisher.issue(channel, channel.entry("0.1.0", 1, "e" * 64, "d" * 64), None)
    with pytest.raises(ValueError, match="PUBLIC_RUNTIME_R2"):
        storage.ReleaseBucket({
            "RUNTIME_R2_ACCOUNT_ID": "0" * 32, "RUNTIME_R2_BUCKET": "private",
            "RUNTIME_R2_ACCESS_KEY_ID": "test", "RUNTIME_R2_SECRET_ACCESS_KEY": "test",
        })
