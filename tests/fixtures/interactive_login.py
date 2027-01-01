import hashlib
import time
from pathlib import Path

from infrastructure.config.private_state import write_private_state
from metadata import const
from protocol.client.cloud_auth import Credentials
from protocol.transport import config


def seed_interactive_login(state: Path) -> None:
    """在测试终端的临时状态目录内准备无需联网续期的凭据。"""
    directory = state / "cloud-auth"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = hashlib.sha256(config.DOMAIN.encode(const.CHARSET)).hexdigest()
    credentials = Credentials(
        access_token="test-only", refresh_token="test-only", expires_at=int(time.time()) + 3600,
    )
    write_private_state(directory / f"{key}.json", credentials.model_dump_json())
