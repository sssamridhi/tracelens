"""API-key use-cases: issue, list, revoke and authenticate per-service ingest keys."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from tracelens.core.exceptions import NotFoundError, UnauthorizedError
from tracelens.core.security import generate_api_key, hash_api_key, looks_like_api_key
from tracelens.db.models import ApiKey
from tracelens.repositories.api_keys import ApiKeyRepository
from tracelens.schemas.api_keys import ApiKeyCreate, ApiKeyCreated, ApiKeyList, ApiKeyOut
from tracelens.services.registry import ServiceRegistry

log = logging.getLogger(__name__)

API_KEY_SCHEME = 'ApiKey realm="tracelens", header="X-API-Key"'
# last_used_at is refreshed at most this often per key to keep ingest writes cheap.
TOUCH_INTERVAL = timedelta(seconds=60)


def to_key_out(key: ApiKey) -> ApiKeyOut:
    return ApiKeyOut(
        id=key.id,
        service=key.service.name,
        name=key.name,
        key_prefix=key.key_prefix,
        created_at=key.created_at,
        last_used_at=key.last_used_at,
        revoked_at=key.revoked_at,
    )


class ApiKeyService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._repo = ApiKeyRepository(session)
        self._registry = ServiceRegistry(session)

    def create(self, service_name: str, payload: ApiKeyCreate) -> ApiKeyCreated:
        service = self._registry.get(service_name)
        generated = generate_api_key()
        key = self._repo.add(
            ApiKey(
                service_id=service.id,
                name=payload.name,
                key_prefix=generated.prefix,
                key_hash=generated.key_hash,
            )
        )
        self._session.commit()
        self._session.refresh(key)  # server-side created_at and the joined service
        log.info(
            "api key created",
            extra={"service": service.name, "key_id": str(key.id), "prefix": key.key_prefix},
        )
        return ApiKeyCreated(**to_key_out(key).model_dump(), key=generated.plaintext)

    def list_for(self, service_name: str) -> ApiKeyList:
        service = self._registry.get(service_name)
        items = [to_key_out(k) for k in self._repo.list_for_service(service.id)]
        return ApiKeyList(items=items, total=len(items))

    def revoke(self, service_name: str, key_id: UUID) -> ApiKeyOut:
        """Idempotent: revoking an already revoked key keeps the original timestamp."""
        service = self._registry.get(service_name)
        key = self._repo.get_for_service(service.id, key_id)
        if key is None:
            raise NotFoundError(f"API key {key_id} not found for service '{service_name}'")
        if key.revoked_at is None:
            key.revoked_at = datetime.now(timezone.utc)
            self._session.commit()
            log.info("api key revoked", extra={"service": service.name, "key_id": str(key.id)})
        return to_key_out(key)

    def authenticate(self, presented: str, *, now: datetime | None = None) -> ApiKey:
        """Resolve a presented key to its row or raise 401. Revoked keys are rejected."""
        if not looks_like_api_key(presented):
            raise UnauthorizedError("Malformed API key", scheme=API_KEY_SCHEME)
        key = self._repo.get_by_hash(hash_api_key(presented))
        if key is None or key.revoked_at is not None:
            # Same message for unknown and revoked: do not confirm a key ever existed.
            raise UnauthorizedError("Unknown or revoked API key", scheme=API_KEY_SCHEME)
        now = now or datetime.now(timezone.utc)
        if key.last_used_at is None or now - key.last_used_at >= TOUCH_INTERVAL:
            self._repo.touch(key.id, now)
            self._session.commit()
            key.last_used_at = now
        return key
