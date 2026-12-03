"""Application error hierarchy.

Raise these from the service/repository layers; ``tracelens.api.errors`` turns
them into a consistent JSON error envelope. Anything else that escapes is a
500, logged with a traceback, and never leaks internals to the client.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any


class AppError(Exception):
    status_code: int = 500
    code: str = "internal_error"

    def __init__(
        self,
        message: str,
        *,
        details: Any | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details
        self.headers = dict(headers) if headers else None


class BadRequestError(AppError):
    status_code = 400
    code = "bad_request"


class UnauthorizedError(AppError):
    """Missing or invalid credentials. Carries a ``WWW-Authenticate`` challenge."""

    status_code = 401
    code = "unauthorized"

    def __init__(self, message: str, *, scheme: str, details: Any | None = None) -> None:
        super().__init__(message, details=details, headers={"WWW-Authenticate": scheme})


class ForbiddenError(AppError):
    """Valid credentials that do not grant this operation."""

    status_code = 403
    code = "forbidden"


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


class RateLimitedError(AppError):
    """Too many events for this key/client. Carries ``Retry-After`` (whole seconds)."""

    status_code = 429
    code = "rate_limited"

    def __init__(self, message: str, *, retry_after: float, details: Any | None = None) -> None:
        super().__init__(
            message, details=details, headers={"Retry-After": str(max(1, math.ceil(retry_after)))}
        )


class ServiceUnavailableError(AppError):
    status_code = 503
    code = "service_unavailable"
