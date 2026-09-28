"""Shared response models."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    """Every non-2xx response from TraceLens uses this envelope."""

    error: ErrorDetail
