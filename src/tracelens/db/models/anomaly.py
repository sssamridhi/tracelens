"""Detected anomalies: a metric bucket that deviated sharply from its recent baseline."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tracelens.db.base import Base
from tracelens.db.models.service import Service

ANOMALY_METRICS = ("error_rate", "p95_latency_ms")


class Anomaly(Base):
    """One (service, metric, bucket) whose value scored above the anomaly threshold.

    ``score`` is the number of baseline standard deviations the bucket's value
    sits above the baseline mean (one-sided: only spikes are anomalies). The
    unique constraint makes detection idempotent: re-running over the same
    bucket never duplicates a row.
    """

    __tablename__ = "anomalies"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    service_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    metric: Mapped[str] = mapped_column(String(20), nullable=False)
    bucket_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    bucket_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    value: Mapped[float] = mapped_column(Double, nullable=False)
    samples: Mapped[int] = mapped_column(Integer, nullable=False)
    baseline_mean: Mapped[float] = mapped_column(Double, nullable=False)
    baseline_stddev: Mapped[float] = mapped_column(Double, nullable=False)
    baseline_buckets: Mapped[int] = mapped_column(Integer, nullable=False)
    score: Mapped[float] = mapped_column(Double, nullable=False)
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    service: Mapped[Service] = relationship(lazy="joined", innerjoin=True)

    __table_args__ = (
        UniqueConstraint(
            "service_id", "metric", "bucket_start", name="uq_anomalies_service_metric_bucket"
        ),
        Index("ix_anomalies_bucket_start", "bucket_start"),
        CheckConstraint("metric IN ('error_rate', 'p95_latency_ms')", name="metric_valid"),
        CheckConstraint("score >= 0", name="score_non_negative"),
        CheckConstraint("samples >= 0", name="samples_non_negative"),
    )

    def __repr__(self) -> str:
        return (
            f"Anomaly(service_id={self.service_id!s}, metric={self.metric!r}, "
            f"score={self.score:.2f})"
        )
