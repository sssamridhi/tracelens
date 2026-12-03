"""Alert rules CRUD and the evaluation state machine.

Evaluation is deterministic given ``now``: every enabled rule's metric is
computed over ``[now - window, now)`` with the same SQL as the metrics API, and
the rule's open instance (if any) is moved through

    (none) ──breach──▶ pending ──held for `for_minutes`──▶ firing ──clear──▶ resolved
                         │ clear                                     ▲
                         ▼                                           │
                      resolved (never fired, no notification)   for_minutes == 0 skips pending

Notifications are *queued* here (outbox rows); ``WebhookNotifier`` delivers them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tracelens.core.config import Settings
from tracelens.core.exceptions import ConflictError, NotFoundError, UnprocessableError
from tracelens.db.models import AlertInstance, AlertRule, Notification
from tracelens.observability.metrics import Metrics
from tracelens.repositories.alerts import (
    AlertInstanceRepository,
    AlertRuleRepository,
    AlertSearch,
    NotificationRepository,
)
from tracelens.repositories.metrics import MetricsCriteria, MetricsRepository
from tracelens.repositories.services import ServiceRepository
from tracelens.schemas.alerts import (
    AlertDetail,
    AlertList,
    AlertMetric,
    AlertOut,
    AlertQueryParams,
    AlertRuleCreate,
    AlertRuleOut,
    AlertRuleUpdate,
    AlertState,
    NotificationOut,
    TransitionOut,
)
from tracelens.schemas.anomalies import AnomalyMetric
from tracelens.services.anomalies import AnomalyDetector
from tracelens.services.metrics import error_rate_of

log = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


def to_rule_out(rule: AlertRule) -> AlertRuleOut:
    return AlertRuleOut(
        id=rule.id,
        name=rule.name,
        description=rule.description,
        enabled=rule.enabled,
        metric=AlertMetric(rule.metric),
        threshold=rule.threshold,
        service=rule.service.name if rule.service is not None else None,
        environment=rule.environment,
        route=rule.route,
        window_minutes=rule.window_minutes,
        for_minutes=rule.for_minutes,
        min_samples=rule.min_samples,
        webhook_url=rule.webhook_url,
        created_at=rule.created_at,
        updated_at=rule.updated_at,
    )


def to_alert_out(instance: AlertInstance) -> AlertOut:
    rule = instance.rule
    return AlertOut(
        id=instance.id,
        rule_id=rule.id,
        rule_name=rule.name,
        metric=AlertMetric(rule.metric),
        service=rule.service.name if rule.service is not None else None,
        state=AlertState(instance.state),
        started_at=instance.started_at,
        fired_at=instance.fired_at,
        resolved_at=instance.resolved_at,
        last_evaluated_at=instance.last_evaluated_at,
        last_value=instance.last_value,
        threshold=instance.threshold,
        samples=instance.samples,
    )


def to_alert_detail(instance: AlertInstance) -> AlertDetail:
    base = to_alert_out(instance)
    return AlertDetail(
        **base.model_dump(),
        notifications=[
            NotificationOut.model_validate(n, from_attributes=True) for n in instance.notifications
        ],
    )


class AlertRuleService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._rules = AlertRuleRepository(session)
        self._services = ServiceRepository(session)

    def _resolve_service_id(self, name: str | None) -> UUID | None:
        if name is None:
            return None
        service = self._services.get_by_name(name)
        if service is None:
            raise UnprocessableError(
                f"Service '{name}' is not registered", details={"unknown_services": [name]}
            )
        return service.id

    def create(self, data: AlertRuleCreate) -> AlertRule:
        if self._rules.get_by_name(data.name) is not None:
            raise ConflictError(f"Alert rule '{data.name}' already exists")
        rule = AlertRule(
            id=uuid4(),
            name=data.name,
            description=data.description,
            enabled=data.enabled,
            metric=data.metric.value,
            threshold=data.threshold,
            service_id=self._resolve_service_id(data.service),
            environment=data.environment,
            route=data.route,
            window_minutes=data.window_minutes,
            for_minutes=data.for_minutes,
            min_samples=data.min_samples,
            webhook_url=data.webhook_url_str,
        )
        try:
            self._rules.add(rule)
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            raise ConflictError(f"Alert rule '{data.name}' already exists") from exc
        self._session.refresh(rule)
        log.info("alert rule created", extra={"rule": rule.name, "rule_id": str(rule.id)})
        return rule

    def get(self, rule_id: UUID) -> AlertRule:
        rule = self._rules.get(rule_id)
        if rule is None:
            raise NotFoundError(f"Alert rule '{rule_id}' not found")
        return rule

    def list_all(self) -> list[AlertRule]:
        return self._rules.list_all()

    def update(self, rule_id: UUID, data: AlertRuleUpdate) -> AlertRule:
        rule = self.get(rule_id)
        changes = data.changes()
        for key, value in changes.items():
            setattr(rule, key, value)
        threshold = rule.threshold
        if rule.metric == AlertMetric.error_rate.value and threshold > 1:
            self._session.rollback()
            raise UnprocessableError("error_rate threshold is a ratio and must be between 0 and 1")
        self._session.commit()
        self._session.refresh(rule)
        log.info("alert rule updated", extra={"rule": rule.name, "fields": sorted(changes)})
        return rule

    def delete(self, rule_id: UUID) -> None:
        rule = self.get(rule_id)
        self._rules.delete(rule)
        self._session.commit()
        log.info("alert rule deleted", extra={"rule": rule.name, "rule_id": str(rule_id)})


@dataclass(frozen=True)
class Evaluation:
    """The outcome of one evaluation pass."""

    evaluated_at: datetime
    rules_evaluated: int
    transitions: list[TransitionOut] = field(default_factory=list)
    notifications_queued: int = 0


class AlertEvaluator:
    def __init__(self, session: Session, settings: Settings, metrics: Metrics) -> None:
        self._session = session
        self._settings = settings
        self._metrics = metrics
        self._rules = AlertRuleRepository(session)
        self._instances = AlertInstanceRepository(session)
        self._notifications = NotificationRepository(session)
        self._aggregates = MetricsRepository(session)
        self._detector = AnomalyDetector(session, settings, metrics)

    # -- measurement --------------------------------------------------------

    def measure(self, rule: AlertRule, now: datetime) -> tuple[float | None, int]:
        """``(value, samples)`` for ``rule`` over its window ending at ``now``."""
        if rule.metric == AlertMetric.anomaly_score.value:
            return self._anomaly_score(rule, now)
        criteria = MetricsCriteria(
            start=now - timedelta(minutes=rule.window_minutes),
            end=now,
            service=rule.service.name if rule.service is not None else None,
            environment=rule.environment,
            route=rule.route,
        )
        agg = self._aggregates.aggregate(criteria)
        if rule.metric == AlertMetric.error_rate.value:
            return error_rate_of(agg.errors, agg.total), agg.total
        return agg.p95_ms, agg.latency_count

    def _anomaly_score(self, rule: AlertRule, now: datetime) -> tuple[float | None, int]:
        """Max score across both anomaly metrics for the rule's scope; None if unscorable."""
        best: float | None = None
        samples = 0
        for metric in AnomalyMetric:
            result = self._detector.baseline(
                metric=metric,
                now=now,
                service=rule.service.name if rule.service is not None else None,
                environment=rule.environment,
                route=rule.route,
            )
            if metric is AnomalyMetric.error_rate:
                samples = result.samples  # events in the bucket
            if result.score is not None and (best is None or result.score > best):
                best = result.score
        return best, samples

    @staticmethod
    def breaching(rule: AlertRule, value: float | None, samples: int) -> bool:
        return value is not None and samples >= rule.min_samples and value > rule.threshold

    # -- state machine ------------------------------------------------------

    def evaluate(self, now: datetime | None = None) -> Evaluation:
        """Evaluate every enabled rule once and commit the resulting transitions."""
        now = now or utcnow()
        transitions: list[TransitionOut] = []
        queued = 0
        rules = self._rules.list_enabled()
        try:
            for rule in rules:
                value, samples = self.measure(rule, now)
                transition, notification = self._apply(rule, value, samples, now)
                if transition is not None:
                    transitions.append(transition)
                    self._metrics.record_alert_transition(transition.to_state.value)
                if notification is not None:
                    queued += 1
            self._session.commit()
        except Exception:
            self._session.rollback()
            self._metrics.record_alert_evaluation("error")
            raise
        self._metrics.record_alert_evaluation("ok")
        self._metrics.set_alerts_firing(self._instances.count_firing())
        if transitions:
            log.info(
                "alert transitions",
                extra={
                    "transitions": [
                        f"{t.rule_name}: {t.from_state.value if t.from_state else '-'}"
                        f" -> {t.to_state.value}"
                        for t in transitions
                    ]
                },
            )
        return Evaluation(
            evaluated_at=now,
            rules_evaluated=len(rules),
            transitions=transitions,
            notifications_queued=queued,
        )

    def _apply(
        self, rule: AlertRule, value: float | None, samples: int, now: datetime
    ) -> tuple[TransitionOut | None, Notification | None]:
        breach = self.breaching(rule, value, samples)
        instance = self._instances.get_open(rule.id)

        if instance is None:
            if not breach:
                return None, None
            instance = AlertInstance(
                id=uuid4(),
                rule_id=rule.id,
                state=AlertState.pending.value,
                started_at=now,
                last_evaluated_at=now,
                last_value=value,
                threshold=rule.threshold,
                samples=samples,
            )
            self._instances.add(instance)
            instance.rule = rule
            from_state = None
            if rule.for_minutes > 0:
                return self._transition(instance, from_state, AlertState.pending, now), None
            return self._fire(instance, from_state, now)

        instance.last_evaluated_at = now
        instance.last_value = value
        instance.samples = samples

        if instance.state == AlertState.pending.value:
            if not breach:
                instance.state = AlertState.resolved.value
                instance.resolved_at = now
                return self._transition(
                    instance, AlertState.pending, AlertState.resolved, now
                ), None
            held = now - instance.started_at
            if held >= timedelta(minutes=rule.for_minutes):
                return self._fire(instance, AlertState.pending, now)
            return None, None

        # firing
        if breach:
            return None, None
        instance.state = AlertState.resolved.value
        instance.resolved_at = now
        transition = self._transition(instance, AlertState.firing, AlertState.resolved, now)
        return transition, self._queue(instance, "resolved", now)

    def _fire(
        self, instance: AlertInstance, from_state: AlertState | None, now: datetime
    ) -> tuple[TransitionOut, Notification | None]:
        instance.state = AlertState.firing.value
        instance.fired_at = now
        transition = self._transition(instance, from_state, AlertState.firing, now)
        return transition, self._queue(instance, "firing", now)

    def _transition(
        self,
        instance: AlertInstance,
        from_state: AlertState | None,
        to_state: AlertState,
        now: datetime,
    ) -> TransitionOut:
        self._session.flush()
        return TransitionOut(
            rule_id=instance.rule_id,
            rule_name=instance.rule.name,
            alert_id=instance.id,
            from_state=from_state,
            to_state=to_state,
            value=instance.last_value,
            threshold=instance.threshold,
            samples=instance.samples,
        )

    def _queue(self, instance: AlertInstance, kind: str, now: datetime) -> Notification | None:
        url = instance.rule.webhook_url
        if not url:
            return None
        notification = Notification(
            id=uuid4(),
            instance_id=instance.id,
            kind=kind,
            url=url,
            status="pending",
            attempts=0,
            next_attempt_at=now,
        )
        self._notifications.add(notification)
        return notification


class AlertQueryService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self._settings = settings
        self._instances = AlertInstanceRepository(session)

    def get(self, alert_id: UUID) -> AlertDetail:
        instance = self._instances.get(alert_id)
        if instance is None:
            raise NotFoundError(f"Alert '{alert_id}' not found")
        return to_alert_detail(instance)

    def search(self, params: AlertQueryParams) -> AlertList:
        limit = params.limit if params.limit is not None else self._settings.default_page_size
        max_limit = self._settings.max_page_size
        if limit > max_limit:
            raise UnprocessableError(
                f"limit must be at most {max_limit}", details={"max_page_size": max_limit}
            )
        rows = self._instances.search(
            AlertSearch(
                rule_id=params.rule_id,
                state=params.state.value if params.state is not None else None,
                service=params.service,
                from_ts=params.from_ts,
                to_ts=params.to_ts,
                limit=limit,
            )
        )
        return AlertList(items=[to_alert_out(row) for row in rows])
