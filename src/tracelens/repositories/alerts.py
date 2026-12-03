"""Data access for alert rules, alert instances and the notification outbox."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from tracelens.db.models import AlertInstance, AlertRule, Notification, Service


@dataclass(frozen=True)
class AlertSearch:
    rule_id: UUID | None = None
    state: str | None = None
    service: str | None = None
    from_ts: datetime | None = None  # inclusive, on started_at
    to_ts: datetime | None = None  # exclusive, on started_at
    limit: int = 100


class AlertRuleRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, rule: AlertRule) -> None:
        self._session.add(rule)
        self._session.flush()

    def get(self, rule_id: UUID) -> AlertRule | None:
        return self._session.get(AlertRule, rule_id)

    def get_by_name(self, name: str) -> AlertRule | None:
        return self._session.scalar(select(AlertRule).where(AlertRule.name == name))

    def list_all(self) -> list[AlertRule]:
        return list(self._session.scalars(select(AlertRule).order_by(AlertRule.name)).all())

    def list_enabled(self) -> list[AlertRule]:
        stmt = select(AlertRule).where(AlertRule.enabled.is_(True)).order_by(AlertRule.name)
        return list(self._session.scalars(stmt).all())

    def delete(self, rule: AlertRule) -> None:
        self._session.delete(rule)
        self._session.flush()


class AlertInstanceRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, instance: AlertInstance) -> None:
        self._session.add(instance)
        self._session.flush()

    def get(self, instance_id: UUID) -> AlertInstance | None:
        stmt = (
            select(AlertInstance)
            .where(AlertInstance.id == instance_id)
            .options(selectinload(AlertInstance.notifications))
        )
        return self._session.scalar(stmt)

    def get_open(self, rule_id: UUID) -> AlertInstance | None:
        """The single pending/firing instance of a rule, if any."""
        stmt = select(AlertInstance).where(
            AlertInstance.rule_id == rule_id, AlertInstance.state != "resolved"
        )
        return self._session.scalar(stmt)

    def count_firing(self) -> int:
        stmt = select(AlertInstance.id).where(AlertInstance.state == "firing")
        return len(self._session.scalars(stmt).all())

    def search(self, criteria: AlertSearch) -> list[AlertInstance]:
        stmt = select(AlertInstance).join(AlertInstance.rule)
        if criteria.rule_id is not None:
            stmt = stmt.where(AlertInstance.rule_id == criteria.rule_id)
        if criteria.state is not None:
            stmt = stmt.where(AlertInstance.state == criteria.state)
        if criteria.service is not None:
            stmt = stmt.join(Service, AlertRule.service_id == Service.id).where(
                Service.name == criteria.service
            )
        if criteria.from_ts is not None:
            stmt = stmt.where(AlertInstance.started_at >= criteria.from_ts)
        if criteria.to_ts is not None:
            stmt = stmt.where(AlertInstance.started_at < criteria.to_ts)
        stmt = stmt.order_by(AlertInstance.started_at.desc(), AlertInstance.id.desc()).limit(
            criteria.limit
        )
        return list(self._session.scalars(stmt).unique().all())

    def fired_or_resolved_between(
        self, start: datetime, end: datetime, *, service_id: UUID | None
    ) -> list[AlertInstance]:
        """Instances that fired or resolved inside ``[start, end)``.

        With ``service_id``, rules scoped to that service *and* global rules
        (``service_id IS NULL``) are included, since both apply to it.
        """
        stmt = select(AlertInstance).join(AlertInstance.rule)
        fired_in = (AlertInstance.fired_at >= start) & (AlertInstance.fired_at < end)
        resolved_in = (
            AlertInstance.fired_at.is_not(None)
            & (AlertInstance.resolved_at >= start)
            & (AlertInstance.resolved_at < end)
        )
        stmt = stmt.where(fired_in | resolved_in)
        if service_id is not None:
            stmt = stmt.where(
                (AlertRule.service_id == service_id) | (AlertRule.service_id.is_(None))
            )
        return list(self._session.scalars(stmt).unique().all())


class NotificationRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, notification: Notification) -> None:
        self._session.add(notification)
        self._session.flush()

    def due(self, now: datetime, *, limit: int = 100) -> list[Notification]:
        stmt = (
            select(Notification)
            .where(Notification.status == "pending", Notification.next_attempt_at <= now)
            .order_by(Notification.next_attempt_at)
            .limit(limit)
        )
        return list(self._session.scalars(stmt).all())
