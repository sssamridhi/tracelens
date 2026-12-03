"""Retention policies: how long to keep events for a scope."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from tracelens.db.base import Base
from tracelens.db.models.service import Service


def scope_key(service: str | None, environment: str | None) -> str:
    """Stable identity of a (service, environment) scope; NULLs would defeat UNIQUE."""
    return f"service={service or '*'}|environment={environment or '*'}"


class RetentionPolicy(Base):
    """Events in the scope are deleted once older than ``days``.

    Scopes nest: service+environment beats service-only beats environment-only
    beats the global policy (both NULL), which in turn overrides the
    ``TRACELENS_DEFAULT_RETENTION_DAYS`` setting.
    """

    __tablename__ = "retention_policies"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    service_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("services.id", ondelete="CASCADE")
    )
    environment: Mapped[str | None] = mapped_column(String(50))
    scope_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    service: Mapped[Service | None] = relationship(lazy="joined")

    __table_args__ = (CheckConstraint("days >= 1 AND days <= 3650", name="days_range"),)

    @property
    def specificity(self) -> int:
        return (2 if self.service_id is not None else 0) + (1 if self.environment else 0)

    def __repr__(self) -> str:
        return f"RetentionPolicy(scope={self.scope_key!r}, days={self.days})"
