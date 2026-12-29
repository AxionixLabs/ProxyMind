# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from agent.domain.mcp_oauth import McpOAuthLoginRequest, McpOAuthTarget
from agent.ports.mcp_oauth import McpOAuthPresenter


class McpOAuthService(typing.Protocol):
    """定义一次显式登录交互，协议适配器只传递地址和最终状态。"""

    async def login(
        self, request: McpOAuthLoginRequest, presenter: McpOAuthPresenter, *, manual: bool = False,
    ) -> None:
        """等待内核完成登录，取消时随同本次管理连接退出。"""
        ...

    async def logout(self, target: McpOAuthTarget) -> bool:
        """请求内核删除指定服务的本地授权，返回是否移除凭据。"""
        ...


if __name__ == '__main__':
    pass
