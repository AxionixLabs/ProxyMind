# -*- coding: utf-8 -*-
# Notes: Licensed runtime only — keep it private.

import typing
from dataclasses import (
    dataclass, field
)

from sidecars.helix.models.model_base import Attachment


@dataclass(slots=True)
class ActionResult:
    ok: bool
    reason: str | None = None
    data: dict[str, typing.Any] | None = None

    @classmethod
    def success(cls, **data: typing.Any) -> "ActionResult":
        return cls(
            ok=True,
            reason=None,
            data=data or None
        )

    @classmethod
    def fail(cls, reason: str, **data: typing.Any) -> "ActionResult":
        return cls(
            ok=False,
            reason=reason,
            data=data or None
        )

    def get(self, key: str, default: typing.Any = None) -> typing.Any:
        return (self.data or {}).get(key, default)

    def to_dict(self) -> dict[str, typing.Any]:
        payload: dict[str, typing.Any] = {"ok": self.ok}

        if self.reason is not None:
            payload["reason"] = self.reason

        if self.data:
            payload["data"] = self.data

        return payload


@dataclass(slots=True)
class SemanticResult:
    ok: bool = True
    text: str = ""
    attachments: list[Attachment] = field(default_factory=list)
    data: dict[str, typing.Any] | None = None
    logs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, typing.Any]:
        return {
            "ok": self.ok,
            "text": self.text,
            "attachments": [
                item.to_dict() if isinstance(item, Attachment) else item
                for item in self.attachments
            ],
            "data": dict(self.data or {}),
            "logs": list(self.logs)
        }


if __name__ == '__main__':
    pass
