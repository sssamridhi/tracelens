"""Prometheus exposition endpoint (mounted at the root, outside the versioned API)."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from tracelens.observability.metrics import EXPOSITION_CONTENT_TYPE, Metrics

router = APIRouter(tags=["observability"])


@router.get(
    "/metrics",
    summary="Prometheus metrics",
    response_class=Response,
    responses={200: {"content": {EXPOSITION_CONTENT_TYPE.split(";")[0]: {}}}},
)
def prometheus_metrics(request: Request) -> Response:
    """Text exposition of TraceLens' own metrics plus counters of ingested events."""
    metrics: Metrics = request.app.state.metrics
    return Response(content=metrics.render(), media_type=EXPOSITION_CONTENT_TYPE)
