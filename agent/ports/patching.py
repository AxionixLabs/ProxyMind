# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing
from collections.abc import Mapping

__all__ = ("WorkspacePatchPort",)


class WorkspacePatchPort(typing.Protocol):
    """定义绑定工作区的文本补丁只读预览契约。"""

    agent_id: str

    def preview_patch(
        self,
        *,
        patch: str,
        expected_sha256: dict[str, str] | None = None,
        force: bool = False,
    ) -> Mapping[str, typing.Any]:
        """生成拟议文件变化，不得写入工作区。"""
        ...


if __name__ == '__main__':
    pass
