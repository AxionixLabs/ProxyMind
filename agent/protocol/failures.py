# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""宿主各入口共用的单条失败说明。协议状态、重试策略与诊断由调用方保留。"""


class KernelUnavailableError(ValueError):
    """本地内核未通过启动前校验，调用方可据此展示专用标题。"""


def failure_message(
    error: BaseException,
    fallback: str = "Operation failed.",
    *,
    location: str = "",
) -> str:
    """仅选择一个原因。文件或目录定位信息只在原消息缺失时提供。"""
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    if isinstance(error, OSError) and isinstance(error.strerror, str) and error.strerror:
        # 系统格式通常同时携带错误码与本地路径，路径由拥有操作上下文的一层提供。
        message = error.strerror.strip()
    else:
        message = str(error).strip()
    message = message or fallback
    if location and location not in message:
        return f"{location} · {message}"
    return message


if __name__ == '__main__':
    pass
