# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

__all__ = ("AppError",)


class _ApplicationBaseError(BaseException):
    """作为可预期入口错误的基础类型。"""


class AppError(_ApplicationBaseError):
    """描述可直接展示给调用方的应用错误。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


if __name__ == '__main__':
    pass
