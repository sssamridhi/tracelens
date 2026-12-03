"""Scheduler leader lock and the per-connection statement timeout."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from tracelens.core.config import Settings
from tracelens.db.session import build_engine
from tracelens.observability.metrics import Metrics
from tracelens.services.scheduler import SCHEDULER_LOCK_KEY, BackgroundScheduler


def test_tick_is_skipped_while_another_process_holds_the_lock(
    app: FastAPI, settings: Settings, clean_tables: None
) -> None:
    jobs_on = Settings(_env_file=None, **(settings.model_dump() | {"alerting_enabled": True}))
    scheduler = BackgroundScheduler(app.state.session_factory, jobs_on, Metrics(version="t"))

    with app.state.engine.connect() as other:
        assert other.execute(
            text("SELECT pg_try_advisory_lock(:k)"), {"k": SCHEDULER_LOCK_KEY}
        ).scalar()
        scheduler._tick()
        assert (scheduler.ticks, scheduler.skipped, scheduler.errors) == (1, 1, 0)
        other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SCHEDULER_LOCK_KEY})

    scheduler._tick()
    assert (scheduler.ticks, scheduler.skipped, scheduler.errors) == (2, 1, 0)

    # The lock is released after the tick, so a second scheduler can take it.
    with app.state.engine.connect() as other:
        assert other.execute(
            text("SELECT pg_try_advisory_lock(:k)"), {"k": SCHEDULER_LOCK_KEY}
        ).scalar()
        other.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": SCHEDULER_LOCK_KEY})


def test_statement_timeout_applies_to_every_connection(settings: Settings) -> None:
    quick = Settings(_env_file=None, **(settings.model_dump() | {"db_statement_timeout_ms": 200}))
    engine = build_engine(quick)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SHOW statement_timeout")).scalar() == "200ms"
            with pytest.raises(OperationalError, match="statement timeout"):
                conn.execute(text("SELECT pg_sleep(2)"))
    finally:
        engine.dispose()


def test_zero_statement_timeout_means_unlimited(settings: Settings) -> None:
    unlimited = Settings(_env_file=None, **(settings.model_dump() | {"db_statement_timeout_ms": 0}))
    engine = build_engine(unlimited)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SHOW statement_timeout")).scalar() == "0"
    finally:
        engine.dispose()
