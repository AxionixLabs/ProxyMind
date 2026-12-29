# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing


class McpOAuthPresenter(typing.Protocol):
    """由 CLI 实现短期授权提示；URL 只输出给用户，不写入模型或观测事件。"""

    async def read_callback(self) -> str:
        """从交互终端隐藏读取一次完整回调地址。"""
        ...

    def authorization_url(self, url: str) -> None:
        """在启动浏览器之前显示并刷新完整授权地址。"""
        ...

    def browser_unavailable(self) -> None:
        """提示用户手动打开已显示的地址，不把浏览器失败视为授权成功。"""
        ...


if __name__ == '__main__':
    pass
