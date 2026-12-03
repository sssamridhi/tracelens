"""Authentication dependencies.

Two credentials exist:

* ``Authorization: Bearer <TRACELENS_ADMIN_TOKEN>`` protects the management
  API (every ``/api/v1`` route except ingest) whenever the token is configured.
  It is mandatory in production (``Settings`` refuses to start without it).
* ``X-API-Key`` identifies the *service* an ingest batch belongs to. A key is
  always validated when presented; whether it is required depends on
  ``Settings.ingest_auth_enforced`` (true in production by default).

Both checks use constant-time comparison / hash lookup and never echo the
credential back.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from tracelens.api.deps import DbDep, SettingsDep
from tracelens.core.config import Settings
from tracelens.core.exceptions import UnauthorizedError
from tracelens.core.security import tokens_match
from tracelens.services.api_keys import API_KEY_SCHEME, ApiKeyService

BEARER_SCHEME = 'Bearer realm="tracelens"'

bearer = HTTPBearer(
    auto_error=False,
    scheme_name="AdminToken",
    description="TRACELENS_ADMIN_TOKEN. Required for the management API when configured.",
)
api_key_header = APIKeyHeader(
    name="X-API-Key",
    auto_error=False,
    scheme_name="ServiceApiKey",
    description="Per-service ingest key issued via POST /api/v1/services/{name}/api-keys.",
)


def admin_token_matches(settings: Settings, authorization: str | None) -> bool:
    """True when no admin token is configured or ``authorization`` carries the right one."""
    if settings.admin_token is None:
        return True
    if not authorization:
        return False
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return False
    return tokens_match(settings.admin_token.get_secret_value(), token.strip())


def require_admin(
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> None:
    if settings.admin_token is None:
        return
    if credentials is None or not tokens_match(
        settings.admin_token.get_secret_value(), credentials.credentials
    ):
        raise UnauthorizedError("Missing or invalid admin token", scheme=BEARER_SCHEME)


@dataclass(frozen=True)
class IngestPrincipal:
    """Who is ingesting: a service (via API key) or an anonymous client address."""

    service_id: UUID | None
    service_name: str | None
    rate_key: str

    @property
    def authenticated(self) -> bool:
        return self.service_id is not None


def authenticate_ingest(
    request: Request,
    settings: SettingsDep,
    db: DbDep,
    presented: Annotated[str | None, Depends(api_key_header)],
) -> IngestPrincipal:
    if presented:
        key = ApiKeyService(db).authenticate(presented)
        return IngestPrincipal(
            service_id=key.service_id, service_name=key.service.name, rate_key=f"key:{key.id}"
        )
    if settings.ingest_auth_enforced:
        raise UnauthorizedError("X-API-Key header required", scheme=API_KEY_SCHEME)
    client = request.client.host if request.client else "unknown"
    return IngestPrincipal(service_id=None, service_name=None, rate_key=f"ip:{client}")


AdminDep = Depends(require_admin)
IngestPrincipalDep = Annotated[IngestPrincipal, Depends(authenticate_ingest)]
