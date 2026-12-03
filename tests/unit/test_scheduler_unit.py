"""The background loop survives a broken database and stops cleanly."""

from __future__ import annotations

import time
from collections.abc import Callable

from fastapi.testclient import TestClient

from tracelens.app import create_app
from tracelens.core.config import Settings

SettingsFactory = Callable[..., Settings]


def test_scheduler_is_not_started_when_alerting_is_disabled(unit_client: TestClient) -> None:
    scheduler = unit_client.app.state.scheduler  # type: ignore[attr-defined]
    assert scheduler._task is None
    assert scheduler.ticks == 0


def test_scheduler_keeps_ticking_through_errors_and_stops_with_the_app(
    unit_settings: Settings,
) -> None:
    settings = Settings(
        _env_file=None,
        **{
            **unit_settings.model_dump(exclude={"database_url"}),
            "database_url": unit_settings.database_url,
            "alerting_enabled": True,
            "alert_evaluation_interval_seconds": 1,
        },
    )
    app = create_app(settings)
    scheduler = app.state.scheduler
    with TestClient(app):
        deadline = time.monotonic() + 10
        while scheduler.ticks < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        assert scheduler.ticks >= 2, "scheduler did not tick twice within 10s"
        assert scheduler.errors == scheduler.ticks  # the database is unreachable
        assert scheduler._task is not None and not scheduler._task.done()
    assert scheduler._task is None
    metrics = app.state.metrics.render().decode()
    assert 'tracelens_alert_evaluations_total{outcome="error"}' in metrics
