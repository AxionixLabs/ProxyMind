import json
from pathlib import Path

import pytest

from agent.protocol.context_usage import (
    ContextUsageRecord,
    SessionTokenUsageRecord,
)


def usage_record(payload):
    """从测试样本直接构造宿主持久化记录。"""
    usage = payload["context_usage"]
    total = usage["total_token_usage"]
    last = usage["last_token_usage"]
    return ContextUsageRecord(
        cid=payload["cid"], sid=payload["sid"], turn_id=payload["turn_id"],
        event_seq=payload["event_seq"], presentation_epoch=payload["presentation_epoch"],
        model_context_window=usage["model_context_window"],
        last_total_tokens=last["total_tokens"] if last is not None else None,
        total_token_usage=SessionTokenUsageRecord(**total) if total is not None else None,
        usage_source=usage["usage_source"], model=usage["model"], route=usage["route"],
    )


@pytest.fixture
def record(fixtures_root: Path):
    fixture = json.loads((fixtures_root / "protocol/context_usage.json").read_text(encoding="utf-8"))
    return usage_record(fixture["event"])
