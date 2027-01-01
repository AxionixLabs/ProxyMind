# -*- coding: utf-8 -*-

from pathlib import Path

import pytest
from loguru import logger
from metadata import const

from observability.reporting import RunReport
from observability import observe, observe_exception
from frontends.output.recording import StreamRecordWriter


@pytest.mark.anyio
async def test_run_report_separates_plain_debug_and_output_records(
    tmp_path: Path,
) -> None:
    report = RunReport(str(tmp_path), label="logging-test")
    writer = StreamRecordWriter(report.output_record_path)

    await writer.open()
    writer.write("assistant-output-marker\n")
    await writer.close()

    logger.debug("diagnostic-log-marker")
    report.close()

    debug_path = Path(report.debug_log)
    output_path = Path(report.output_record_path)
    debug_text = debug_path.read_text(encoding="utf-8")
    output_text = output_path.read_text(encoding="utf-8")

    run = tmp_path / "Run_logging-test"
    assert Path(report.total_path) == run / "Collection"
    assert debug_path == run / "Recovery" / "debug.log"
    assert output_path == run / "Recovery" / "output.log"
    assert "diagnostic-log-marker" in debug_text
    assert "assistant-output-marker" not in debug_text
    assert "assistant-output-marker" in output_text
    assert "diagnostic-log-marker" not in output_text
    assert "\x1b[" not in debug_text
    assert "<level>" not in debug_text
    assert "<green>" not in debug_text

    closed_text = debug_path.read_text(encoding="utf-8")
    logger.error("closed-log-marker")
    assert debug_path.read_text(encoding="utf-8") == closed_text


def test_exception_diagnostics_preserve_cause_without_private_payload(tmp_path: Path) -> None:
    report = RunReport(str(tmp_path), label="failure-test")
    try:
        try:
            raise OSError("credential-sentinel")
        except OSError as cause:
            raise RuntimeError("body-sentinel") from cause
    except RuntimeError as error:
        observe_exception("test.failed", error, include_message=False)
    finally:
        report.close()
    log = Path(report.debug_log).read_text(encoding="utf-8")
    assert "error_type=RuntimeError" in log
    assert "OSError" in log and "test_exception_diagnostics" in log
    assert "sentinel" not in log


def test_observable_events_use_stable_single_line_fields(tmp_path: Path) -> None:
    report = RunReport(str(tmp_path), label="observable-test")

    observe(
        "tool.complete",
        tool="shell_command",
        ok=True,
        elapsed_ms=42,
        detail="first line\nsecond line",
    )
    observe_exception("tool.failed", ValueError("invalid input"))
    report.close()

    lines = Path(report.debug_log).read_text(encoding="utf-8").splitlines()

    assert lines
    assert all(line.startswith(f"{const.APP_DESC} :: ") for line in lines)
    assert any(
        "event=tool.complete | tool=shell_command | ok=true | elapsed_ms=42"
        in line
        for line in lines
    )
    assert any('detail="first line second line"' in line for line in lines)
    assert any(
        "event=tool.failed | error_type=ValueError | error=\"invalid input\""
        in line
        for line in lines
    )
