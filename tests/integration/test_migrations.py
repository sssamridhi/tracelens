"""The migration chain must be reversible and must match the ORM models exactly."""

from __future__ import annotations

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine, inspect
from sqlalchemy.pool import NullPool

from tracelens.db.base import Base

EXPECTED_TABLES = {"services", "events"}


def test_downgrade_to_base_and_upgrade_again(
    migrated_database_url: str, alembic_config: Config
) -> None:
    engine = create_engine(migrated_database_url, poolclass=NullPool)
    try:
        command.downgrade(alembic_config, "base")
        assert not EXPECTED_TABLES & set(inspect(engine).get_table_names())

        command.upgrade(alembic_config, "head")
        assert set(inspect(engine).get_table_names()) >= EXPECTED_TABLES
    finally:
        engine.dispose()


def test_models_and_migrations_are_in_sync(migrated_database_url: str) -> None:
    """``alembic revision --autogenerate`` would produce an empty migration."""
    engine = create_engine(migrated_database_url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection, opts={"compare_type": True})
            diff = compare_metadata(context, Base.metadata)
    finally:
        engine.dispose()
    assert diff == []
