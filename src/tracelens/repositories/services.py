"""Data access for the ``services`` table. No business rules live here."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tracelens.db.models import Service


class ServiceRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_name(self, name: str) -> Service | None:
        return self._session.scalar(select(Service).where(Service.name == name))

    def get_by_names(self, names: Iterable[str]) -> dict[str, Service]:
        wanted = set(names)
        if not wanted:
            return {}
        rows = self._session.scalars(select(Service).where(Service.name.in_(wanted))).all()
        return {service.name: service for service in rows}

    def list_all(self) -> list[Service]:
        return list(self._session.scalars(select(Service).order_by(Service.name)).all())

    def count(self) -> int:
        return self._session.scalar(select(func.count()).select_from(Service)) or 0

    def add(self, service: Service) -> Service:
        self._session.add(service)
        self._session.flush()
        return service
