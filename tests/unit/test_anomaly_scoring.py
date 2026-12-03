"""Pure scoring maths for anomaly detection."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tracelens.repositories.metrics import BucketRow
from tracelens.schemas.anomalies import AnomalyMetric
from tracelens.services.anomalies import STDDEV_FLOOR, Baseline, align_down, compute_baseline

T0 = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)  # fixed, far from the wall clock
STEP = timedelta(minutes=5)


def row(offset: int, *, total: int = 100, errors: int = 0, p95: float | None = 100.0) -> BucketRow:
    start = T0 - STEP * offset
    return BucketRow(
        bucket_start=start,
        total=total,
        errors=errors,
        latency_count=total if p95 is not None else 0,
        avg_ms=p95,
        p50_ms=p95,
        p95_ms=p95,
        p99_ms=p95,
    )


def score(
    rows: list[BucketRow], metric: AnomalyMetric = AnomalyMetric.error_rate, **kw: int
) -> Baseline:
    options = {"min_samples": 10, "min_baseline_buckets": 3}
    options.update(kw)
    return compute_baseline(rows, metric=metric, bucket_start=T0 - STEP, bucket_end=T0, **options)


@pytest.mark.parametrize(
    "moment, expected_minute",
    [(T0 + timedelta(minutes=4, seconds=59), 0), (T0 + timedelta(minutes=5), 5), (T0, 0)],
)
def test_align_down_to_bucket_boundary(moment: datetime, expected_minute: int) -> None:
    assert align_down(moment, STEP) == T0.replace(minute=expected_minute)


def test_flat_baseline_and_spike_scores_against_the_floor() -> None:
    # Six baseline buckets at 1% errors, current bucket at 10%.
    rows = [row(i, errors=1) for i in range(2, 8)] + [row(1, errors=10)]
    result = score(rows)
    assert result.scorable and result.baseline_buckets == 6
    assert result.mean == pytest.approx(0.01) and result.stddev == pytest.approx(0.0)
    assert result.score == pytest.approx((0.10 - 0.01) / STDDEV_FLOOR[AnomalyMetric.error_rate])
    assert result.is_anomaly(3.0) and not result.is_anomaly(10.0)


def test_scores_are_one_sided() -> None:
    rows = [row(i, errors=20) for i in range(2, 8)] + [row(1, errors=0)]  # improvement
    result = score(rows)
    assert result.score == 0.0 and not result.is_anomaly(0.5)


def test_noisy_baseline_uses_its_own_stddev() -> None:
    rows = [row(i, errors=e) for i, e in zip(range(2, 8), (0, 10, 0, 10, 0, 10), strict=True)] + [
        row(1, errors=20)
    ]
    result = score(rows)
    assert result.mean == pytest.approx(0.05) and result.stddev == pytest.approx(0.05)
    assert result.score == pytest.approx((0.20 - 0.05) / 0.05)


def test_empty_buckets_are_gaps_not_zeros() -> None:
    rows = [row(2, errors=1), row(4, errors=1), row(6, errors=1), row(1, errors=10)]
    result = score(rows)
    assert result.baseline_buckets == 3 and result.scorable


@pytest.mark.parametrize(
    "rows, reason",
    [
        ([row(i, errors=1) for i in range(2, 8)], "no_value"),  # nothing in the current bucket
        (
            [row(i, errors=1) for i in range(2, 8)] + [row(1, total=5, errors=5)],
            "insufficient_samples",
        ),
        ([row(2, errors=1), row(3, errors=1), row(1, errors=10)], "insufficient_baseline"),
    ],
)
def test_unscorable_buckets_report_why(rows: list[BucketRow], reason: str) -> None:
    result = score(rows)
    assert not result.scorable and result.reason == reason and result.score is None
    assert not result.is_anomaly(0.0)


def test_latency_metric_uses_p95_and_latency_sample_count() -> None:
    rows = [row(i, p95=100.0) for i in range(2, 8)] + [row(1, p95=160.0)]
    result = score(rows, metric=AnomalyMetric.p95_latency_ms)
    assert result.value == 160.0 and result.samples == 100
    assert result.score == pytest.approx(60.0 / STDDEV_FLOOR[AnomalyMetric.p95_latency_ms])

    no_latency = [row(i, p95=100.0) for i in range(2, 8)] + [row(1, p95=None)]
    assert score(no_latency, metric=AnomalyMetric.p95_latency_ms).reason == "no_value"
