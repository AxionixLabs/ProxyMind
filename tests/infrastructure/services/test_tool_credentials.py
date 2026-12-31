# -*- coding: utf-8 -*-

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import jwt
import pytest

from infrastructure.errors import AppError
from infrastructure.services import tool_credentials
from protocol.transport.auth import derive_hs256_secret


@pytest.fixture
def state(tmp_path: Path):
    root = tmp_path / "user-state"
    with patch.object(tool_credentials, "default_state_home", return_value=root) as resolve:
        yield root
        resolve.assert_called_with(environment={})


def test_concurrent_first_use_produces_one_private_key_and_distinct_user_grants(state: Path) -> None:
    start = Barrier(8)

    def read():
        start.wait(timeout=5)
        return tool_credentials.signing_key()

    assert not state.exists()
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(read) for _ in range(8)]
        keys = {future.result() for future in futures}
    key, = keys
    path = state / "tool-service" / "signing.key"
    assert key == path.read_bytes()
    assert len(bytes.fromhex(key.decode())) == 32
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0
        assert path.parent.stat().st_mode & 0o077 == 0
    identifiers = set()
    for profile in ("app", "api"):
        token = tool_credentials.issue_tool_token(profile)
        issued = int(jwt.get_unverified_header(token)["kid"]) * 300
        claims = jwt.decode(token, derive_hs256_secret(key, ts=issued), algorithms=["HS256"], audience="tool-service-mcp")
        assert claims["profile"] == profile
        identifiers.add(claims["jti"])
    assert len(identifiers) == 2


def test_invalid_existing_key_fails_closed_without_overwrite(state: Path) -> None:
    tool_credentials.signing_key()
    path = state / "tool-service" / "signing.key"
    path.write_bytes(b"x" * 64)
    with pytest.raises(AppError, match="Invalid"):
        tool_credentials.signing_key()
    assert path.read_bytes() == b"x" * 64


@pytest.mark.skipif(os.name == "nt", reason="POSIX file mode and link checks")
@pytest.mark.parametrize("case", ["broad_key", "broad_directory", "directory_link", "key_link", "lock_link"])
def test_untrusted_state_never_accepts_or_replaces_existing_data(state: Path, case: str) -> None:
    original = tool_credentials.signing_key()
    directory = state / "tool-service"
    path = directory / "signing.key"
    target = state / "other"
    target.write_bytes(original)
    target.chmod(0o600)
    if case == "broad_key":
        path.chmod(0o644)
    elif case == "broad_directory":
        directory.chmod(0o755)
    elif case == "directory_link":
        destination = directory.rename(state / "original")
        directory.symlink_to(destination, target_is_directory=True)
    else:
        path.unlink()
        if case == "lock_link":
            path = path.with_suffix(".lock")
            path.unlink()
        path.symlink_to(target)
    with pytest.raises(AppError):
        tool_credentials.signing_key()
    assert target.read_bytes() == original


if __name__ == '__main__':
    pass
