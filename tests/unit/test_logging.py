from __future__ import annotations

import json
import logging
import sys

from tracelens.core.config import LogFormat, Settings
from tracelens.core.logging import (
    ConsoleFormatter,
    JsonFormatter,
    configure_logging,
    request_id_var,
)


def make_record(msg: str = "hello %s", *args: object, **extra: object) -> logging.LogRecord:
    record = logging.LogRecord(
        name="tests", level=logging.INFO, pathname=__file__, lineno=1, msg=msg, args=args,
        exc_info=None,
    )  # fmt: skip
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_formatter_emits_core_fields_request_id_and_extras() -> None:
    token = request_id_var.set("req-1")
    try:
        line = JsonFormatter().format(make_record("hello %s", "world", count=3))
    finally:
        request_id_var.reset(token)

    payload = json.loads(line)
    assert payload["message"] == "hello world"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "tests"
    assert payload["request_id"] == "req-1"
    assert payload["count"] == 3
    assert payload["timestamp"].endswith("Z")


def test_json_formatter_omits_request_id_outside_a_request() -> None:
    payload = json.loads(JsonFormatter().format(make_record("plain")))
    assert "request_id" not in payload


def test_json_formatter_includes_exception_text() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        record = make_record("failed")
        record.exc_info = sys.exc_info()
    payload = json.loads(JsonFormatter().format(record))
    assert "ValueError: boom" in payload["exception"]


def test_console_formatter_layout() -> None:
    token = request_id_var.set("req-2")
    try:
        line = ConsoleFormatter().format(make_record("hello %s", "there", count=7))
    finally:
        request_id_var.reset(token)
    assert "INFO" in line
    assert "[req-2]" in line
    assert "tests: hello there" in line
    assert line.endswith("count=7")


def test_configure_logging_installs_single_root_handler_with_chosen_format() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql://u:p@h/db",
        log_format=LogFormat.json,
        log_level="WARNING",
    )
    configure_logging(settings)

    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert isinstance(root.handlers[0].formatter, JsonFormatter)
    assert root.level == logging.WARNING
    assert logging.getLogger("uvicorn.access").propagate is False
    assert logging.getLogger("httpx").level == logging.WARNING
