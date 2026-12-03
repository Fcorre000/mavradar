"""The JSON log lines Cloud Logging reads (backend guide, section 7)."""

import json
import logging
import sys
from datetime import UTC, datetime

from app.log import JsonFormatter


def line(record: logging.LogRecord) -> dict[str, object]:
    return json.loads(JsonFormatter().format(record))


def test_a_line_carries_severity_message_and_the_extra_fields() -> None:
    record = logging.makeLogRecord(
        {
            "name": "app.services.notifications",
            "levelname": "WARNING",
            "levelno": logging.WARNING,
            "msg": "push %s: %d dead",
            "args": ("blocked", 1),
            "crossing_id": "794980D",
            "event_id": "0b9e7f42",
        }
    )

    assert line(record) == {
        "severity": "WARNING",
        "message": "push blocked: 1 dead",
        "logger": "app.services.notifications",
        "crossing_id": "794980D",
        "event_id": "0b9e7f42",
    }


def test_an_exception_keeps_its_traceback_in_the_message() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord(
            "app.main", logging.ERROR, __file__, 1, "loading failed", None, sys.exc_info()
        )

    out = line(record)

    assert out["severity"] == "ERROR"
    assert str(out["message"]).startswith("loading failed\nTraceback")
    assert "ValueError: boom" in str(out["message"])


def test_a_value_json_cant_hold_becomes_text() -> None:
    at = datetime(2026, 12, 3, 17, 5, tzinfo=UTC)
    record = logging.makeLogRecord({"msg": "seen", "last_seen": at})

    assert line(record)["last_seen"] == str(at)
