# -*- coding: utf-8 -*-

import secrets

import pytest

from protocol.transport import config


@pytest.fixture(autouse=True)
def isolated_request_signing(monkeypatch: pytest.MonkeyPatch) -> None:
    """为离线请求提供独立签名材料，避免依赖开发机或生产环境配置。"""
    signing_key = secrets.token_urlsafe(32)
    monkeypatch.setattr(config, "service_secret", lambda: signing_key)
