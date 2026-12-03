"""Engine and session factory construction.

Nothing here is module-level state: the application builds an engine at
start-up from its settings and stores it on ``app.state``; tests build their
own. This keeps configuration explicit and makes the app easy to instantiate
more than once in one process.
"""

from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from tracelens.core.config import Settings


def connect_args(settings: Settings) -> dict[str, str]:
    """libpq options applied to every connection (``statement_timeout`` guards the pool)."""
    if settings.db_statement_timeout_ms <= 0:
        return {}
    return {"options": f"-c statement_timeout={settings.db_statement_timeout_ms}"}


def build_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        pool_pre_ping=True,
        echo=settings.db_echo,
        connect_args=connect_args(settings),
    )


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    # expire_on_commit=False lets us return committed ORM objects from the
    # service layer without triggering lazy re-loads during serialisation.
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
