# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====


class EidosError(Exception):
    """内核连接、协议或回执错误。"""


class TransportClosedError(EidosError):
    """连接丢失，不能推断已发送操作的执行结果。"""


class UnauthorizedError(TransportClosedError):
    """升级请求未通过身份校验，此时尚未发送任何内核操作。"""


class JsonRpcError(EidosError):
    """保留服务端明确返回的错误码与说明。"""

    def __init__(self, code: int, message: str) -> None:
        """区分明确拒绝和执行结果未知。"""
        super().__init__(f"JSON-RPC error {code}: {message}")
        self.code = code
        self.message = message


class InvalidRequestError(JsonRpcError):
    """请求结构或状态不允许。"""


class InvalidParamsError(JsonRpcError):
    """参数被服务端拒绝。"""


class InternalRpcError(JsonRpcError):
    """服务端内部执行错误。"""


def rpc_error(code: int, message: str) -> JsonRpcError:
    """将宿主需要区分的错误码映射为具名异常。"""
    errors = {-32600: InvalidRequestError, -32602: InvalidParamsError, -32603: InternalRpcError}
    return errors.get(code, JsonRpcError)(code, message)


if __name__ == '__main__':
    pass
