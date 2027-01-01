# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

import typing

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
)


class ModelCapabilities(BaseModel):
    """Eidos 按精确模型标识保存的能力配置。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    context_window: int | None = Field(default=None, gt=1)
    max_output_tokens: PositiveInt | None = None
    image_input: bool | None = None
    apply_patch: bool | None = None
    tools: bool | None = None
    function_only: bool | None = None
    parallel_tool_calls: bool | None = None
    stream_usage: bool | None = None


class ModelProvider(BaseModel):
    """校验客户端可交给本地内核的原生供应商配置。"""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    name: str | None = Field(default=None, min_length=1)
    base_url: str = ""
    wire_api: typing.Literal["responses", "chat", "anthropic"] = "responses"
    experimental_bearer_token: str | None = Field(default=None, repr=False, pattern=r"^[^\r\n]*$")
    models: dict[str, ModelCapabilities] = Field(default_factory=dict)
    request_max_retries: int | None = Field(default=None, ge=0)
    stream_max_retries: int | None = Field(default=None, ge=0)
    stream_idle_timeout_ms: PositiveInt | None = None
    requires_openai_auth: bool | None = None
    supports_websockets: bool | None = None
    supports_standalone_web_search: bool | None = None


if __name__ == '__main__':
    pass
