from __future__ import annotations

from fastapi import APIRouter

from tracelens.api.v1 import (
    alert_rules,
    alerts,
    anomalies,
    events,
    incidents,
    metrics,
    retention,
    services,
)

router = APIRouter()
router.include_router(services.router)
router.include_router(events.router)
router.include_router(metrics.router)
router.include_router(alert_rules.router)
router.include_router(alerts.router)
router.include_router(incidents.router)
router.include_router(anomalies.router)
router.include_router(retention.router)
