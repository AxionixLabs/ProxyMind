# -*- coding: utf-8 -*-

import os

import pytest

from agent.adapters.protocol.native_config import NativeRuntime
from protocol.eidos.client import EidosClient


@pytest.fixture
async def kernel_client(repository_root, tmp_path, tmp_path_factory):
    """通过正式管理连接检查本机构建的内核，隔离配置和用户家目录。"""
    binary = NativeRuntime.discover(repository_root, repository_root).binary
    if binary is None or not binary.is_file() or not os.access(binary, os.X_OK):
        pytest.skip("Requires EIDOS_SERVER_BIN")
    runtime = NativeRuntime(binary, tmp_path_factory.mktemp("kernel-home"))
    config = await runtime.configure(str(tmp_path), {}, None, operation="management")
    async with EidosClient(config) as client:
        await client.initialize()
        yield client
