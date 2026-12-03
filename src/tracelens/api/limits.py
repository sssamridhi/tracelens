"""Request body size limit (pure ASGI).

Requests that declare a ``Content-Length`` above the limit are answered with
413 before any body is read. Requests without a length (chunked uploads) are
counted as they stream and cut off once they exceed the limit: the wrapped
``receive`` raises a Starlette ``HTTPException`` (FastAPI re-raises those
untouched while reading a body, whereas any other exception becomes a 400),
which the application's handler turns into the same 413 envelope. Only HTTP
scopes are affected.
"""

from __future__ import annotations

import logging

from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from tracelens.api.errors import error_response
from tracelens.observability.metrics import Metrics

log = logging.getLogger(__name__)

PAYLOAD_TOO_LARGE = "payload_too_large"


def too_large_message(limit: int) -> str:
    return f"Request body exceeds the limit of {limit} bytes"


class BodyTooLarge(HTTPException):
    def __init__(self, limit: int) -> None:
        super().__init__(status_code=413, detail=too_large_message(limit))
        self.details = {"max_request_body_bytes": limit}


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp, *, max_bytes: int, metrics: Metrics) -> None:
        self.app = app
        self._max = max_bytes
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = Headers(scope=scope).get("content-length")
        if declared is not None and declared.isdigit() and int(declared) > self._max:
            self._metrics.record_body_rejected()
            response = error_response(
                413,
                PAYLOAD_TOO_LARGE,
                too_large_message(self._max),
                {"max_request_body_bytes": self._max, "content_length": int(declared)},
            )
            await response(scope, receive, send)
            return

        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self._max:
                    self._metrics.record_body_rejected()
                    raise BodyTooLarge(self._max)
            return message

        await self.app(scope, limited_receive, send)
