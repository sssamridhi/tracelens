"""Service registration use-cases."""

from __future__ import annotations

import logging

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from tracelens.core.exceptions import ConflictError, NotFoundError
from tracelens.db.models import Service
from tracelens.repositories.services import ServiceRepository
from tracelens.schemas.services import ServiceCreate

log = logging.getLogger(__name__)


class ServiceRegistry:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._repo = ServiceRepository(session)

    def register(self, data: ServiceCreate) -> Service:
        if self._repo.get_by_name(data.name) is not None:
            raise ConflictError(f"Service '{data.name}' is already registered")

        service = Service(name=data.name, description=data.description)
        try:
            self._repo.add(service)
            self._session.commit()
        except IntegrityError as exc:
            # Lost a race with a concurrent registration of the same name.
            self._session.rollback()
            raise ConflictError(f"Service '{data.name}' is already registered") from exc

        log.info(
            "service registered", extra={"service": service.name, "service_id": str(service.id)}
        )
        return service

    def get(self, name: str) -> Service:
        service = self._repo.get_by_name(name)
        if service is None:
            raise NotFoundError(f"Service '{name}' not found")
        return service

    def list_all(self) -> tuple[list[Service], int]:
        services = self._repo.list_all()
        return services, len(services)
