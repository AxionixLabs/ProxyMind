# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from abc import (
    ABC,
    abstractmethod,
)

from .resume import (
    ResumePickerRequest,
    ResumePickerResult,
    ResumePreview,
)


class ResumePickerScreenPort(ABC):
    """描述 Screen 提供的 Resume picker 生命周期能力。"""

    @abstractmethod
    def set_resume_picker(
        self,
        active: bool,
        *,
        request: ResumePickerRequest | None = None,
        generation: int = 0,
    ) -> bool:
        """切换 Resume picker 画面并返回是否发生变化。"""
        raise NotImplementedError

    @abstractmethod
    async def wait_resume_picker(self) -> ResumePickerResult:
        """等待当前 Resume picker 返回选择或取消。"""
        raise NotImplementedError

    @abstractmethod
    def set_resume_preview(
        self,
        preview: ResumePreview,
        *,
        generation: int,
    ) -> bool:
        """提交属于当前 picker generation 的 preview 结果。"""
        raise NotImplementedError


if __name__ == '__main__':
    pass
