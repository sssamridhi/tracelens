"""Retention policies and the purge that enforces them.

Each event is governed by the most specific matching policy:
service+environment > service > environment > global policy > the
``TRACELENS_DEFAULT_RETENTION_DAYS`` setting (0 = keep forever). The purge
walks policies from most to least specific; each less specific scope excludes
the (service, environment) combinations already governed by a more specific
one, so a broad policy never deletes what a narrow one wants kept.

Deletion is batched (``retention_batch_size`` rows per statement, oldest
first) so a large backlog never holds one long transaction or lock.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tracelens.core.config import Settings
from tracelens.core.exceptions import ConflictError, NotFoundError, UnprocessableError
from tracelens.db.models import RetentionPolicy
from tracelens.db.models.retention import scope_key
from tracelens.observability.metrics import Metrics
from tracelens.repositories.retention import (
    EventPurgeRepository,
    RetentionPolicyRepository,
    Scope,
)
from tracelens.repositories.services import ServiceRepository
from tracelens.schemas.retention import (
    PurgeResponse,
    PurgeScope,
    RetentionPolicyCreate,
    RetentionPolicyList,
    RetentionPolicyOut,
    RetentionPolicyUpdate,
)

log = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(tz=timezone.utc)


def to_policy_out(policy: RetentionPolicy) -> RetentionPolicyOut:
    return RetentionPolicyOut(
        id=policy.id,
        service=policy.service.name if policy.service is not None else None,
        environment=policy.environment,
        days=policy.days,
        created_at=policy.created_at,
        updated_at=policy.updated_at,
    )


class RetentionPolicyService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self._session = session
        self._settings = settings
        self._policies = RetentionPolicyRepository(session)
        self._services = ServiceRepository(session)

    def create(self, data: RetentionPolicyCreate) -> RetentionPolicy:
        service_id: UUID | None = None
        if data.service is not None:
            service = self._services.get_by_name(data.service)
            if service is None:
                raise UnprocessableError(
                    f"Service '{data.service}' is not registered",
                    details={"unknown_services": [data.service]},
                )
            service_id = service.id
        key = scope_key(data.service, data.environment)
        if self._policies.get_by_scope_key(key) is not None:
            raise ConflictError(f"A retention policy for scope {key} already exists")
        policy = RetentionPolicy(
            id=uuid4(),
            service_id=service_id,
            environment=data.environment,
            scope_key=key,
            days=data.days,
        )
        try:
            self._policies.add(policy)
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            raise ConflictError(f"A retention policy for scope {key} already exists") from exc
        self._session.refresh(policy)
        log.info("retention policy created", extra={"scope": key, "days": policy.days})
        return policy

    def get(self, policy_id: UUID) -> RetentionPolicy:
        policy = self._policies.get(policy_id)
        if policy is None:
            raise NotFoundError(f"Retention policy '{policy_id}' not found")
        return policy

    def list_all(self) -> RetentionPolicyList:
        return RetentionPolicyList(
            items=[to_policy_out(p) for p in self._policies.list_all()],
            default_days=self._settings.default_retention_days,
        )

    def update(self, policy_id: UUID, data: RetentionPolicyUpdate) -> RetentionPolicy:
        policy = self.get(policy_id)
        policy.days = data.days
        self._session.commit()
        self._session.refresh(policy)
        return policy

    def delete(self, policy_id: UUID) -> None:
        policy = self.get(policy_id)
        self._policies.delete(policy)
        self._session.commit()
        log.info("retention policy deleted", extra={"scope": policy.scope_key})


@dataclass(frozen=True)
class _Plan:
    policy: RetentionPolicy | None  # None = configured default
    scope: Scope
    days: int
    excluded: list[Scope]


class RetentionPurger:
    def __init__(self, session: Session, settings: Settings, metrics: Metrics) -> None:
        self._session = session
        self._settings = settings
        self._metrics = metrics
        self._policies = RetentionPolicyRepository(session)
        self._events = EventPurgeRepository(session)

    def plan(self) -> list[_Plan]:
        policies = sorted(self._policies.list_all(), key=lambda p: (-p.specificity, p.scope_key))
        plans: list[_Plan] = []
        seen: list[tuple[Scope, int]] = []  # (scope, specificity) already planned
        for policy in policies:
            scope = Scope(policy.service_id, policy.environment)
            excluded = [s for s, spec in seen if spec > policy.specificity]
            plans.append(_Plan(policy, scope, policy.days, excluded))
            seen.append((scope, policy.specificity))
        has_global = any(p.policy is not None and p.policy.specificity == 0 for p in plans)
        if not has_global and self._settings.default_retention_days > 0:
            plans.append(
                _Plan(
                    None,
                    Scope(None, None),
                    self._settings.default_retention_days,
                    [s for s, _ in seen],
                )
            )
        return plans

    def run(self, now: datetime | None = None, *, dry_run: bool = False) -> PurgeResponse:
        now = now or utcnow()
        scopes: list[PurgeScope] = []
        total = batches = 0
        try:
            for plan in self.plan():
                cutoff = now - timedelta(days=plan.days)
                if dry_run:
                    deleted = self._events.count(plan.scope, cutoff, plan.excluded)
                else:
                    deleted = 0
                    while True:
                        n = self._events.delete_batch(
                            plan.scope,
                            cutoff,
                            plan.excluded,
                            limit=self._settings.retention_batch_size,
                        )
                        if n == 0:
                            break
                        self._session.commit()
                        deleted += n
                        batches += 1
                total += deleted
                policy = plan.policy
                scopes.append(
                    PurgeScope(
                        policy_id=policy.id if policy is not None else None,
                        service=policy.service.name if policy and policy.service else None,
                        environment=policy.environment if policy is not None else None,
                        days=plan.days,
                        cutoff=cutoff,
                        events=deleted,
                    )
                )
        except Exception:
            self._session.rollback()
            if not dry_run:
                self._metrics.record_purge("error")
            raise
        if not dry_run:
            self._metrics.record_purge("ok", deleted=total)
            if total:
                log.info("retention purge", extra={"events_deleted": total, "batches": batches})
        return PurgeResponse(
            ran_at=now, dry_run=dry_run, scopes=scopes, total_events=total, batches=batches
        )
