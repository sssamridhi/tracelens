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


def build_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_pre_ping=True,
        echo=settings.db_echo,
    )


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    # expire_on_commit=False lets us return committed ORM objects from the
    # service layer without triggering lazy re-loads during serialisation.
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
