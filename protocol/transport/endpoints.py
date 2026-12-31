# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import os
import typing
from urllib.parse import urlparse

from protocol.schema.json_value import JsonValue
from protocol.transport import config

SERVICE_DOMAIN_ENV = "RUNTIME_SERVICE_DOMAIN"


def normalize_domain(value: typing.Any) -> str:
    """规范化服务域名；空值或非法值返回空字符串。"""
    domain = str(value or "").strip().rstrip("/")
    if not domain:
        return ""

    parsed = urlparse(domain)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""

    return domain


class ServiceEndpoints(object):
    """远端服务 endpoint 解析器。"""

    def __init__(
        self,
        *,
        default_domain: str,
        env_name: str = SERVICE_DOMAIN_ENV
    ) -> None:
        """设置默认服务地址及部署配置项名称。"""
        self.default_domain = normalize_domain(default_domain)
        self.env_name = str(env_name or SERVICE_DOMAIN_ENV)
        self.configured = ""

    def configure(self, domain: typing.Any) -> str:
        """配置运行时远端服务域名；非法或空值会清空覆盖。"""
        self.configured = normalize_domain(domain)
        return self.configured

    def domain(self) -> str:
        """返回当前远端服务域名。"""
        return (
            self.configured
            or normalize_domain(os.environ.get(self.env_name))
            or self.default_domain
            or config.DOMAIN.rstrip("/")
        )

    def endpoint(self, path: typing.Any) -> str:
        """基于当前远端服务域名拼接完整 URL。"""
        return f"{self.domain()}/{str(path or '').lstrip('/')}"

    def credential_origin(self, service: JsonValue = None) -> str:
        """显式部署地址无效时停止请求，订阅和云工具密钥只发送到可信服务源。"""
        local_domain = service.get("domain", "") if isinstance(service, dict) else ""
        if not isinstance(local_domain, str):
            raise ValueError("服务地址必须是字符串")
        origin = (self.configured or os.getenv(self.env_name, "").strip()
                  or local_domain.strip() or self.default_domain).rstrip("/")
        parsed = urlparse(origin)
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not parsed.hostname or parsed.username is not None or parsed.path or parsed.params
                or parsed.query or parsed.fragment or "\\" in origin
                or parsed.port == 0 or any(c.isspace() or ord(c) < 32 for c in origin)
                or not (parsed.scheme == "https" or (parsed.scheme == "http" and local))):
            raise ValueError("服务地址必须为 HTTPS 服务源或本机回环地址")
        return origin


service_endpoints = ServiceEndpoints(default_domain=config.DOMAIN)


if __name__ == '__main__':
    pass
