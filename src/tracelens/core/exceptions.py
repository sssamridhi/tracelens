"""Application error hierarchy.

Raise these from the service/repository layers; ``tracelens.api.errors`` turns
them into a consistent JSON error envelope. Anything else that escapes is a
500, logged with a traceback, and never leaks internals to the client.
"""

from __future__ import annotations

from typing import Any


class AppError(Exception):
    status_code: int = 500
    code: str = "internal_error"

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class BadRequestError(AppError):
    status_code = 400
    code = "bad_request"


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"


class UnprocessableError(AppError):
    """The request is well-formed but semantically invalid (e.g. unknown service)."""

    status_code = 422
    code = "unprocessable"


class ServiceUnavailableError(AppError):
    status_code = 503
    code = "service_unavailable"
