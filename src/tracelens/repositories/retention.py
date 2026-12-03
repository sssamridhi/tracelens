"""Data access for retention policies and the batched purge of old events."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import ColumnElement, and_, delete, func, not_, or_, select, true
from sqlalchemy.orm import Session

from tracelens.db.models import Event, RetentionPolicy


@dataclass(frozen=True)
class Scope:
    service_id: UUID | None
    environment: str | None

    def condition(self) -> ColumnElement[bool]:
        parts: list[ColumnElement[bool]] = []
        if self.service_id is not None:
            parts.append(Event.service_id == self.service_id)
        if self.environment is not None:
            parts.append(Event.environment == self.environment)
        return and_(*parts) if parts else true()


class RetentionPolicyRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, policy: RetentionPolicy) -> None:
        self._session.add(policy)
        self._session.flush()

    def get(self, policy_id: UUID) -> RetentionPolicy | None:
        return self._session.get(RetentionPolicy, policy_id)

    def get_by_scope_key(self, key: str) -> RetentionPolicy | None:
        stmt = select(RetentionPolicy).where(RetentionPolicy.scope_key == key)
        return self._session.scalar(stmt)

    def list_all(self) -> list[RetentionPolicy]:
        stmt = select(RetentionPolicy).order_by(RetentionPolicy.scope_key)
        return list(self._session.scalars(stmt).all())

    def delete(self, policy: RetentionPolicy) -> None:
        self._session.delete(policy)
        self._session.flush()


class EventPurgeRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    @staticmethod
    def _where(scope: Scope, cutoff: datetime, excluded: list[Scope]) -> ColumnElement[bool]:
        condition = and_(scope.condition(), Event.timestamp < cutoff)
        if excluded:
            condition = and_(condition, not_(or_(*(s.condition() for s in excluded))))
        return condition

    def count(self, scope: Scope, cutoff: datetime, excluded: list[Scope]) -> int:
        stmt = select(func.count()).select_from(Event).where(self._where(scope, cutoff, excluded))
        return int(self._session.scalar(stmt) or 0)

    def delete_batch(
        self, scope: Scope, cutoff: datetime, excluded: list[Scope], *, limit: int
    ) -> int:
        """Delete up to ``limit`` matching rows (oldest first); returns the number deleted."""
        victims = (
            select(Event.id)
            .where(self._where(scope, cutoff, excluded))
            .order_by(Event.timestamp)
            .limit(limit)
        )
        stmt = delete(Event).where(Event.id.in_(victims))
        result = self._session.execute(stmt)
        return int(result.rowcount)  # type: ignore[attr-defined]
