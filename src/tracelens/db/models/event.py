from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tracelens.db.base import Base
from tracelens.db.models.service import Service

EVENT_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


class Event(Base):
    """A single log line / request event emitted by a service."""

    __tablename__ = "events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # When the event happened, as reported by the producer (always stored in UTC).
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # When TraceLens accepted it.
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("services.id", ondelete="RESTRICT"), nullable=False
    )
    environment: Mapped[str] = mapped_column(String(50), nullable=False)
    route: Mapped[str | None] = mapped_column(String(255))
    method: Mapped[str | None] = mapped_column(String(10))
    status_code: Mapped[int | None] = mapped_column(SmallInteger)
    latency_ms: Mapped[float | None] = mapped_column(Double)
    level: Mapped[str] = mapped_column(String(10), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(128))
    # W3C trace context of the request that produced the event (lowercase hex).
    trace_id: Mapped[str | None] = mapped_column(String(32))
    span_id: Mapped[str | None] = mapped_column(String(16))

    # Services are few and small; an inner join is cheap and lets responses
    # carry the service name without a second query.
    service: Mapped[Service] = relationship(lazy="joined", innerjoin=True)

    __table_args__ = (
        # Primary access path: "events for service X, newest first".
        Index("ix_events_service_id_timestamp", "service_id", "timestamp"),
        # Global timeline queries.
        Index("ix_events_timestamp", "timestamp"),
        # Look up a request across services; partial index keeps it small.
        Index(
            "ix_events_correlation_id",
            "correlation_id",
            postgresql_where=text("correlation_id IS NOT NULL"),
        ),
        # Jump from a trace in Tempo to the events it produced.
        Index("ix_events_trace_id", "trace_id", postgresql_where=text("trace_id IS NOT NULL")),
        CheckConstraint(
            "status_code IS NULL OR (status_code >= 100 AND status_code <= 599)",
            name="status_code_range",
        ),
        CheckConstraint("latency_ms IS NULL OR latency_ms >= 0", name="latency_ms_non_negative"),
        CheckConstraint(
            "level IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')", name="level_valid"
        ),
    )

    def __repr__(self) -> str:
        return f"Event(id={self.id!s}, service_id={self.service_id!s}, level={self.level!r})"
