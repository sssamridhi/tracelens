from __future__ import annotations

from fastapi import APIRouter

from tracelens.api.v1 import events, services

router = APIRouter()
router.include_router(services.router)
router.include_router(events.router)
