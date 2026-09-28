from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from tracelens.core.config import Settings
from tracelens.core.exceptions import UnprocessableError
from tracelens.schemas.metrics import (
    Bucket,
    MetricsQueryParams,
    TimeseriesQueryParams,
    WindowQueryParams,
)
from tracelens.services.metrics import error_rate_of, resolve_window

NOW = datetime(2026, 9, 28, 12, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


@pytest.mark.parametrize(
    ("bucket", "seconds"),
    [("1m", 60), ("5m", 300), ("15m", 900), ("1h", 3600), ("1d", 86400)],
)
def test_bucket_steps(bucket: str, seconds: int) -> None:
    assert Bucket(bucket).step == timedelta(seconds=seconds)


def test_timeseries_params_default_bucket_and_aliases() -> None:
    params = TimeseriesQueryParams.model_validate(
        {"from": "2026-09-28T10:00:00Z", "to": "2026-09-28T11:00:00Z", "service": "api"}
    )
    assert params.bucket is Bucket.m5
    assert params.from_ts == NOW - 2 * HOUR
    assert params.to_ts == NOW - HOUR
    assert params.service == "api"


def test_invalid_bucket_is_rejected() -> None:
    with pytest.raises(ValidationError):
        TimeseriesQueryParams.model_validate({"bucket": "7m"})


def test_inverted_window_is_rejected() -> None:
    with pytest.raises(ValidationError, match="'from' must be earlier"):
        MetricsQueryParams(from_ts=NOW, to_ts=NOW - HOUR)


def test_window_defaults_to_the_last_span_ending_now() -> None:
    window = resolve_window(WindowQueryParams(), now=NOW, default_span=HOUR)
    assert (window.start, window.end) == (NOW - HOUR, NOW)


def test_window_with_only_from_ends_now() -> None:
    window = resolve_window(WindowQueryParams(from_ts=NOW - 3 * HOUR), now=NOW, default_span=HOUR)
    assert (window.start, window.end) == (NOW - 3 * HOUR, NOW)


def test_window_with_only_to_spans_default_before_it() -> None:
    window = resolve_window(WindowQueryParams(to_ts=NOW - HOUR), now=NOW, default_span=HOUR)
    assert (window.start, window.end) == (NOW - 2 * HOUR, NOW - HOUR)


def test_window_starting_in_the_future_is_unprocessable() -> None:
    with pytest.raises(UnprocessableError, match="later than the end"):
        resolve_window(WindowQueryParams(from_ts=NOW + HOUR), now=NOW, default_span=HOUR)


def test_error_rate_of() -> None:
    assert error_rate_of(0, 0) is None
    assert error_rate_of(0, 4) == 0.0
    assert error_rate_of(1, 4) == 0.25


def test_metrics_settings_defaults_and_bounds() -> None:
    settings = Settings(_env_file=None, database_url="postgresql://u:p@h/db")
    assert settings.default_metrics_window_minutes == 60
    assert settings.max_timeseries_points == 1000
    with pytest.raises(ValidationError):
        Settings(_env_file=None, database_url="postgresql://u:p@h/db", max_timeseries_points=0)
