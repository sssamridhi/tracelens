"""Request context middleware (pure ASGI).

* Assigns a request id (honouring a sane incoming ``X-Request-ID``), binds it
  to a context variable so every log line in the request carries it, and
  echoes it back in the response.
* Emits one structured access-log line per request with method, path, status
  and duration.
* Records the Prometheus HTTP metrics (count, duration, in-progress) with the
  matched route template as the ``route`` label.
* Converts any unhandled exception into the 500 error envelope. This has to
  happen here rather than in a FastAPI ``Exception`` handler: Starlette runs
  those in its outermost middleware, after this one has already unwound, so the
  request id would be missing from both the log line and the response.
"""

from __future__ import annotations

import logging
import re
import time
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tracelens.api.errors import error_response
from tracelens.core.logging import request_id_var
from tracelens.observability.metrics import Metrics
from tracelens.observability.routes import RouteTemplates

log = logging.getLogger(__name__)
access_log = logging.getLogger("tracelens.access")

REQUEST_ID_HEADER = "X-Request-ID"
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def _incoming_request_id(scope: Scope) -> str | None:
    value = Headers(scope=scope).get(REQUEST_ID_HEADER.lower())
    if value and _SAFE_REQUEST_ID.match(value):
        return value
    return None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, *, metrics: Metrics, route_templates: RouteTemplates) -> None:
        self.app = app
        self._metrics = metrics
        self._route_templates = route_templates

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _incoming_request_id(scope) or uuid4().hex
        token = request_id_var.set(request_id)
        status_code = 500
        response_started = False
        started = time.perf_counter()
        self._metrics.http_in_progress.inc()

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                status_code = message["status"]
                response_started = True
                MutableHeaders(scope=message).append(REQUEST_ID_HEADER, request_id)
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            if response_started:
                raise  # too late to replace a partially sent response
            log.exception(
                "unhandled error", extra={"method": scope["method"], "path": scope["path"]}
            )
            response = error_response(500, "internal_error", "Internal server error")
            await response(scope, receive, send_with_request_id)
        finally:
            elapsed = time.perf_counter() - started
            route = self._route_templates.match(scope["path"])
            self._metrics.http_in_progress.dec()
            self._metrics.observe_http(
                method=scope["method"], route=route, status=status_code, seconds=elapsed
            )
            client = scope.get("client")
            access_log.info(
                "request completed",
                extra={
                    "method": scope["method"],
                    "path": scope["path"],
                    "route": route,
                    "status": status_code,
                    "duration_ms": round(elapsed * 1000, 2),
                    "client": client[0] if client else None,
                },
            )
            request_id_var.reset(token)
