# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

from urllib.parse import urlsplit

from mcp import types as mcp_types

from agent.application.mcp.elicitation import (
    elicitation_form,
    elicitation_text,
)
from agent.domain.mcp_elicitation import (
    ElicitationRequest,
    McpInvocation,
)
from agent.protocol.json_value import (
    freeze_json,
    thaw_object,
)


def elicitation_request(
    params: mcp_types.ElicitRequestParams,
    *,
    request_id: str,
    server: str,
    invocation: McpInvocation,
) -> ElicitationRequest:
    """把 SDK 载荷收窄为普通字段或安全 URL；不保留外部字典、任务或扩展元数据。"""
    if params.task is not None:
        raise ValueError("Task elicitation is not supported")
    if isinstance(params, mcp_types.ElicitRequestURLParams):
        message = elicitation_text(params.message)
        url = elicitation_text(params.url, limit=8192)
        if any(char.isspace() or ord(char) < 32 for char in url) or "\\" in url:
            raise ValueError("Invalid elicitation URL")
        parsed = urlsplit(url)
        host = parsed.hostname
        if not host or parsed.username is not None or parsed.password is not None or parsed.port == 0:
            raise ValueError("Invalid elicitation URL authority")
        if parsed.scheme != "https" and not (parsed.scheme == "http" and host in {"localhost", "127.0.0.1", "::1"}):
            raise ValueError("Elicitation URLs require HTTPS or loopback HTTP")
        identity = elicitation_text(params.elicitationId, limit=256)
        if not identity:
            raise ValueError("Missing URL elicitation identity")
        return ElicitationRequest(request_id, server, invocation, message, url=url,
            url_host=host.encode("idna").decode("ascii"), elicitation_id=identity)
    schema = thaw_object(freeze_json(params.requestedSchema, field_name="elicitation schema"), field_name="elicitation schema")
    return elicitation_form(
        schema, message=params.message, request_id=request_id, server=server, invocation=invocation,
    )


if __name__ == '__main__':
    pass
