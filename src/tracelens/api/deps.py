"""FastAPI dependencies. Everything comes from ``app.state`` so nothing is global."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from tracelens.core.config import Settings
from tracelens.core.ratelimit import TokenBucketLimiter
from tracelens.observability.metrics import Metrics
from tracelens.streaming.broadcaster import Broadcaster


def get_settings_dep(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_db(request: Request) -> Iterator[Session]:
    """One session per request. ``close()`` also rolls back anything left open."""
    session: Session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_metrics(request: Request) -> Metrics:
    metrics: Metrics = request.app.state.metrics
    return metrics


def get_broadcaster(request: Request) -> Broadcaster:
    broadcaster: Broadcaster = request.app.state.broadcaster
    return broadcaster


def get_rate_limiter(request: Request) -> TokenBucketLimiter:
    limiter: TokenBucketLimiter = request.app.state.rate_limiter
    return limiter


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
DbDep = Annotated[Session, Depends(get_db)]
MetricsDep = Annotated[Metrics, Depends(get_metrics)]
BroadcasterDep = Annotated[Broadcaster, Depends(get_broadcaster)]
RateLimiterDep = Annotated[TokenBucketLimiter, Depends(get_rate_limiter)]
