from __future__ import annotations

from fastapi import APIRouter

from tracelens.api.auth import AdminDep
from tracelens.api.v1 import (
    alert_rules,
    alerts,
    anomalies,
    api_keys,
    events,
    incidents,
    metrics,
    retention,
    services,
)

router = APIRouter()
# Ingest (and the WebSocket stream) authenticate on their own; everything else is the
# management API and requires the admin token whenever one is configured.
router.include_router(events.router)
for managed in (
    services.router,
    api_keys.router,
    metrics.router,
    alert_rules.router,
    alerts.router,
    incidents.router,
    anomalies.router,
    retention.router,
):
    router.include_router(managed, dependencies=[AdminDep])
