"""Alerting tables: rules, their firing instances, and the webhook notification outbox."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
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

ALERT_METRICS = ("error_rate", "p95_latency_ms", "anomaly_score")
ALERT_STATES = ("pending", "firing", "resolved")
NOTIFICATION_KINDS = ("firing", "resolved")
NOTIFICATION_STATUSES = ("pending", "delivered", "failed")


class AlertRule(Base):
    """A threshold on a reliability metric over a sliding window.

    ``service_id`` NULL means the rule spans every service. The condition must
    hold for ``for_minutes`` before an instance fires (0 fires immediately) and
    needs at least ``min_samples`` events in the window to be evaluated at all.
    """

    __tablename__ = "alert_rules"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    metric: Mapped[str] = mapped_column(String(20), nullable=False)
    threshold: Mapped[float] = mapped_column(Double, nullable=False)
    service_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("services.id", ondelete="RESTRICT")
    )
    environment: Mapped[str | None] = mapped_column(String(50))
    route: Mapped[str | None] = mapped_column(String(255))
    window_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    for_minutes: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    min_samples: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    webhook_url: Mapped[str | None] = mapped_column(String(2048))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    service: Mapped[Service | None] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint(
            "metric IN ('error_rate', 'p95_latency_ms', 'anomaly_score')", name="metric_valid"
        ),
        CheckConstraint("threshold >= 0", name="threshold_non_negative"),
        CheckConstraint(
            "window_minutes >= 1 AND window_minutes <= 1440", name="window_minutes_range"
        ),
        CheckConstraint("for_minutes >= 0 AND for_minutes <= 1440", name="for_minutes_range"),
        CheckConstraint("min_samples >= 1", name="min_samples_positive"),
    )

    def __repr__(self) -> str:
        return f"AlertRule(id={self.id!s}, name={self.name!r}, metric={self.metric!r})"


class AlertInstance(Base):
    """One episode of a rule's condition being met: pending → firing → resolved.

    At most one non-resolved instance exists per rule (partial unique index).
    A pending instance whose condition clears before ``for_minutes`` elapse is
    resolved with ``fired_at`` NULL; it never fired and never notified.
    """

    __tablename__ = "alert_instances"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    rule_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_rules.id", ondelete="CASCADE"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(10), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_value: Mapped[float | None] = mapped_column(Double)
    threshold: Mapped[float] = mapped_column(Double, nullable=False)
    samples: Mapped[int] = mapped_column(Integer, nullable=False)

    rule: Mapped[AlertRule] = relationship(lazy="joined", innerjoin=True)
    notifications: Mapped[list[Notification]] = relationship(
        back_populates="instance",
        cascade="all, delete-orphan",
        order_by="Notification.created_at",
    )

    __table_args__ = (
        Index("ix_alert_instances_rule_id_started_at", "rule_id", "started_at"),
        Index("ix_alert_instances_started_at", "started_at"),
        Index(
            "uq_alert_instances_open_rule",
            "rule_id",
            unique=True,
            postgresql_where=text("state <> 'resolved'"),
        ),
        CheckConstraint("state IN ('pending', 'firing', 'resolved')", name="state_valid"),
    )

    def __repr__(self) -> str:
        return f"AlertInstance(id={self.id!s}, rule_id={self.rule_id!s}, state={self.state!r})"


class Notification(Base):
    """Outbox row for one webhook delivery; retried with backoff until delivered or exhausted."""

    __tablename__ = "notifications"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("alert_instances.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    url: Mapped[str] = mapped_column(String(2048), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    response_status: Mapped[int | None] = mapped_column(SmallInteger)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    instance: Mapped[AlertInstance] = relationship(back_populates="notifications")

    __table_args__ = (
        Index(
            "ix_notifications_pending",
            "next_attempt_at",
            postgresql_where=text("status = 'pending'"),
        ),
        CheckConstraint("kind IN ('firing', 'resolved')", name="kind_valid"),
        CheckConstraint("status IN ('pending', 'delivered', 'failed')", name="status_valid"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
    )

    def __repr__(self) -> str:
        return f"Notification(id={self.id!s}, kind={self.kind!r}, status={self.status!r})"
