"""Data access for detected anomalies."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from tracelens.db.models import Anomaly, Service


@dataclass(frozen=True)
class AnomalySearch:
    service: str | None = None
    metric: str | None = None
    min_score: float | None = None
    from_ts: datetime | None = None  # inclusive, on bucket_start
    to_ts: datetime | None = None  # exclusive, on bucket_start
    limit: int = 100


class AnomalyRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def insert_if_new(self, anomaly: Anomaly) -> bool:
        """Insert unless the same (service, metric, bucket) was already recorded."""
        values = {
            c.name: getattr(anomaly, c.name)
            for c in Anomaly.__table__.columns
            if c.name != "detected_at"
        }
        # RETURNING yields a row only when the insert happened (psycopg reports no
        # usable rowcount for ON CONFLICT DO NOTHING here).
        stmt = (
            insert(Anomaly)
            .values(**values)
            .on_conflict_do_nothing(constraint="uq_anomalies_service_metric_bucket")
            .returning(Anomaly.id)
        )
        return self._session.execute(stmt).scalar_one_or_none() is not None

    def get(self, anomaly_id: UUID) -> Anomaly | None:
        return self._session.get(Anomaly, anomaly_id)

    def search(self, criteria: AnomalySearch) -> list[Anomaly]:
        stmt = select(Anomaly).join(Anomaly.service)
        if criteria.service is not None:
            stmt = stmt.where(Service.name == criteria.service)
        if criteria.metric is not None:
            stmt = stmt.where(Anomaly.metric == criteria.metric)
        if criteria.min_score is not None:
            stmt = stmt.where(Anomaly.score >= criteria.min_score)
        if criteria.from_ts is not None:
            stmt = stmt.where(Anomaly.bucket_start >= criteria.from_ts)
        if criteria.to_ts is not None:
            stmt = stmt.where(Anomaly.bucket_start < criteria.to_ts)
        stmt = stmt.order_by(Anomaly.bucket_start.desc(), Anomaly.score.desc()).limit(
            criteria.limit
        )
        return list(self._session.scalars(stmt).all())

    def between(self, start: datetime, end: datetime, *, service_id: UUID | None) -> list[Anomaly]:
        stmt = select(Anomaly).where(Anomaly.bucket_start >= start, Anomaly.bucket_start < end)
        if service_id is not None:
            stmt = stmt.where(Anomaly.service_id == service_id)
        return list(self._session.scalars(stmt).all())
