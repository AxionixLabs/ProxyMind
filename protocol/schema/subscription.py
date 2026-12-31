# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""定义设备订阅开通与恢复的独立响应结构。"""

import typing
from urllib.parse import (
    parse_qs,
    urlsplit,
)

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

_Text = typing.Annotated[str, Field(min_length=1, pattern=r"\S")]
_CHAT_BRAND_PARAMS = frozenset({"brand_name", "brand_icon", "welcome_text", "page_title"})


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore", frozen=True, hide_input_in_errors=True)


class AgentCredential(_Record):
    """只保留客户端访问所需的设备凭据和权限信息。"""

    token: _Text = Field(repr=False)
    credential_type: typing.Literal["api_key"]
    public_id: _Text
    scopes: list[str]


class _Access(_Record):
    ws_url: _Text
    ws_token: _Text = Field(repr=False)
    resume_token: _Text = Field(repr=False)
    credential: AgentCredential
    web_url: _Text = Field(repr=False)

    @field_validator("ws_url")
    @classmethod
    def _check_ws(cls, value: str) -> str:
        """只接受正式订阅端点，不向重写路径或查询参数追加令牌。"""
        url = urlsplit(value)
        if (url.scheme not in {"ws", "wss"} or not url.hostname or url.username is not None
                or url.path != "/v1/agents/ws" or url.query or url.fragment):
            raise ValueError("invalid subscription WebSocket endpoint")
        return value

    @field_validator("web_url")
    @classmethod
    def _check_web(cls, value: str) -> str:
        """校验订阅对话页及其公开品牌参数，保留服务端原始编码。"""
        url = urlsplit(value)
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                or url.path != "/chat" or url.fragment):
            raise ValueError("invalid chat page endpoint")
        try:
            params = parse_qs(
                url.query, keep_blank_values=True, strict_parsing=True,
                errors="strict", max_num_fields=len(_CHAT_BRAND_PARAMS),
            )
        except ValueError:
            raise ValueError("invalid chat page endpoint") from None
        if any(name not in _CHAT_BRAND_PARAMS or len(values) != 1 or not values[0].strip()
               for name, values in params.items()):
            raise ValueError("invalid chat page endpoint")
        return value


class _Session(_Record):
    session_id: _Text
    device_id: _Text
    agent_id: _Text


class AgentOpenData(_Access):
    """新订阅携带服务端分配的会话和设备身份。"""

    session: _Session


class AgentResumeData(_Access):
    """恢复响应显式绑定原会话与可回放范围。"""

    session_id: _Text
    resumable: bool
    next_seq: int = Field(ge=0)
    replay_from_seq: int = Field(ge=0)
    replay_to_seq: int = Field(ge=0)


class _Success(_Record):
    ok: bool

    @field_validator("ok")
    @classmethod
    def _require_success(cls, value: bool) -> bool:
        """只将显式成功信封交给握手流程。"""
        if not value:
            raise ValueError("subscription response was not successful")
        return value


class AgentOpenResponse(_Success):
    data: AgentOpenData


class AgentResumeResponse(_Success):
    data: AgentResumeData


if __name__ == '__main__':
    pass
