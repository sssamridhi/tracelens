"""Data access for the ``api_keys`` table."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from tracelens.db.models import ApiKey


class ApiKeyRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_hash(self, key_hash: str) -> ApiKey | None:
        return self._session.scalar(select(ApiKey).where(ApiKey.key_hash == key_hash))

    def get_for_service(self, service_id: UUID, key_id: UUID) -> ApiKey | None:
        return self._session.scalar(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.service_id == service_id)
        )

    def list_for_service(self, service_id: UUID) -> list[ApiKey]:
        stmt = select(ApiKey).where(ApiKey.service_id == service_id).order_by(ApiKey.created_at)
        return list(self._session.scalars(stmt).all())

    def add(self, key: ApiKey) -> ApiKey:
        self._session.add(key)
        self._session.flush()
        return key

    def touch(self, key_id: UUID, when: datetime) -> None:
        """Record use without loading the row; one UPDATE, no ORM state to refresh."""
        self._session.execute(update(ApiKey).where(ApiKey.id == key_id).values(last_used_at=when))
