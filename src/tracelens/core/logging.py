"""Structured logging.

Two output formats are supported:

* ``json``    - one JSON object per line (for containers / log shippers)
* ``console`` - human-readable, for local development

Both include the current request id (see ``tracelens.api.middleware``) when one
is bound to the context, the active OpenTelemetry ``trace_id``/``span_id`` when
tracing is enabled (so a log line can be jumped to its trace in Grafana), and
any ``extra={...}`` fields passed to the logger.
"""

from __future__ import annotations

import json
import logging
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

from tracelens.core.config import LogFormat, Settings
from tracelens.observability.tracing import current_trace_ids

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# Attributes present on every LogRecord; anything else was passed via ``extra``.
_RESERVED_RECORD_ATTRS = frozenset(
    {
        "name", "msg", "args", "levelname", "levelno", "pathname", "filename", "module",
        "exc_info", "exc_text", "stack_info", "lineno", "funcName", "created", "msecs",
        "relativeCreated", "thread", "threadName", "processName", "process", "message",
        "asctime", "taskName",
    }
)  # fmt: skip


def _extra_fields(record: logging.LogRecord) -> dict[str, Any]:
    return {k: v for k, v in record.__dict__.items() if k not in _RESERVED_RECORD_ATTRS}


def _timestamp(record: logging.LogRecord) -> str:
    dt = datetime.fromtimestamp(record.created, tz=timezone.utc)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": _timestamp(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = request_id_var.get()
        if request_id:
            payload["request_id"] = request_id
        ids = current_trace_ids()
        if ids is not None:
            payload["trace_id"], payload["span_id"] = ids
        payload.update(_extra_fields(record))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        request_id = request_id_var.get() or "-"
        line = (
            f"{_timestamp(record)} {record.levelname:<8} [{request_id}] "
            f"{record.name}: {record.getMessage()}"
        )
        extras = _extra_fields(record)
        ids = current_trace_ids()
        if ids is not None:
            extras = {"trace_id": ids[0], "span_id": ids[1], **extras}
        if extras:
            line += " " + " ".join(f"{k}={v}" for k, v in extras.items())
        if record.exc_info:
            line += "\n" + self.formatException(record.exc_info)
        return line


def configure_logging(settings: Settings) -> None:
    """Install a single stdout handler on the root logger.

    Uvicorn's own loggers are routed through the same handler so that all output
    shares one format. Uvicorn's access log is disabled because the request
    middleware emits a richer access line (with request id and duration).
    """
    formatter: logging.Formatter = (
        JsonFormatter() if settings.log_format is LogFormat.json else ConsoleFormatter()
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(settings.log_level)

    for name in ("uvicorn", "uvicorn.error"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False

    # SQLAlchemy is chatty at INFO when echo is on; keep it at WARNING otherwise.
    logging.getLogger("sqlalchemy.engine").setLevel(
        logging.INFO if settings.db_echo else logging.WARNING
    )
    # HTTP client libraries log every request at INFO; that is noise here.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
