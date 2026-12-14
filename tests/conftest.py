"""Shared pytest fixtures.

Unit tests (``tests/unit``) never touch a database: they use ``unit_app`` /
``unit_client`` wired to an unreachable DSN.

Integration tests (``tests/integration``, auto-marked ``integration``) run
against a real PostgreSQL, chosen in this order:

1. ``TRACELENS_TEST_DATABASE_URL`` if set in the environment or ``.env``
   (docker compose, CI service, ...).
   The database named in the URL is created if it does not exist yet.
2. Otherwise an embedded PostgreSQL from the optional ``pgserver`` package,
   started in ``.pgdata/`` for the duration of the session.
3. Otherwise the integration tests are skipped with an explanation.

The schema is applied with Alembic rather than ``Base.metadata.create_all`` so
the migration chain is exercised on every run. Tables are truncated around
each integration test.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from dotenv import dotenv_values
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from tracelens.app import create_app
from tracelens.core.config import Environment, LogFormat, Settings

ROOT = Path(__file__).resolve().parents[1]
TEST_DB_NAME = "tracelens_test"

# Let TRACELENS_TEST_DATABASE_URL come from a local .env as well as the environment. Only that
# one key is read: loading the whole file would leak a developer's runtime settings into tests.
_TEST_DATABASE_URL = os.environ.get("TRACELENS_TEST_DATABASE_URL") or dotenv_values(
    ROOT / ".env"
).get("TRACELENS_TEST_DATABASE_URL")

# Port 1 never hosts PostgreSQL; connect_timeout keeps readiness checks fast.
UNREACHABLE_DATABASE_URL = (
    "postgresql+psycopg://tracelens:none@127.0.0.1:1/tracelens?connect_timeout=1"
)

# Deliberately small limits so batch/page boundaries are cheap to exercise.
COMMON_SETTINGS: dict[str, Any] = {
    "env": Environment.test,
    "log_format": LogFormat.console,
    "log_level": "WARNING",
    "max_batch_size": 50,
    "default_page_size": 10,
    "max_page_size": 100,
    "default_metrics_window_minutes": 60,
    "max_timeseries_points": 100,
    # The scheduler is exercised explicitly; tests drive evaluation and purges by hand.
    "alerting_enabled": False,
    "retention_enabled": False,
    "alert_webhook_max_attempts": 3,
    "alert_webhook_backoff_seconds": 60,
    "max_timeline_items": 50,
    # Anomaly detection: small buckets/baselines so tests need little data.
    "anomaly_detection_enabled": False,
    "anomaly_bucket_minutes": 5,
    "anomaly_baseline_buckets": 6,
    "anomaly_min_baseline_buckets": 4,
    "anomaly_min_samples": 5,
    "anomaly_score_threshold": 3.0,
    # Security: the shared apps run open; dedicated tests build apps with auth and limits on.
    "ingest_auth_required": False,
    "ingest_rate_limit_per_minute": 0,
}


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if "integration" in item.path.parts:
            item.add_marker(pytest.mark.integration)


# --------------------------------------------------------------------------- unit


@pytest.fixture(scope="session")
def unit_settings() -> Settings:
    return Settings(_env_file=None, database_url=UNREACHABLE_DATABASE_URL, **COMMON_SETTINGS)


@pytest.fixture(scope="session")
def traced_settings(unit_settings: Settings) -> Callable[..., Settings]:
    """Build settings with tracing enabled; ``database_url`` defaults to the unreachable DSN.

    ``otel_console_export`` is set only to satisfy validation; tests inject an
    in-memory exporter through ``create_app(..., span_exporter=...)``.
    """

    def make(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            **COMMON_SETTINGS,
            "database_url": unit_settings.database_url,
            "otel_enabled": True,
            "otel_console_export": True,
        }
        values.update(overrides)
        return Settings(_env_file=None, **values)

    return make


@pytest.fixture(scope="session")
def unit_app(unit_settings: Settings) -> FastAPI:
    return create_app(unit_settings)


@pytest.fixture()
def unit_client(unit_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(unit_app) as client:
        yield client


# -------------------------------------------------------------------- integration


def _with_psycopg(url: str) -> str:
    return make_url(url).set(drivername="postgresql+psycopg").render_as_string(hide_password=False)


def _ensure_database(url: str) -> None:
    """Create the test database if the server does not have it yet."""
    parsed = make_url(url)
    engine = create_engine(
        parsed.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool
    )
    try:
        with engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": parsed.database},
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{parsed.database}"'))
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    if _TEST_DATABASE_URL:
        url = _with_psycopg(_TEST_DATABASE_URL)
        _ensure_database(url)
        yield url
        return

    try:
        import pgserver
    except ImportError:
        pytest.skip(
            "Integration tests need PostgreSQL: set TRACELENS_TEST_DATABASE_URL "
            'or install the embedded server with `pip install -e ".[dev,localdb]"`'
        )

    server = pgserver.get_server(ROOT / ".pgdata")
    try:
        url = _with_psycopg(server.get_uri(TEST_DB_NAME))
        _ensure_database(url)
        yield url
    finally:
        server.cleanup()


@pytest.fixture(scope="session")
def alembic_config(database_url: str) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    cfg.attributes["skip_logging_config"] = True
    return cfg


@pytest.fixture(scope="session")
def migrated_database_url(database_url: str, alembic_config: Config) -> str:
    command.upgrade(alembic_config, "head")
    return database_url


@pytest.fixture(scope="session")
def settings(migrated_database_url: str) -> Settings:
    return Settings(_env_file=None, database_url=migrated_database_url, **COMMON_SETTINGS)


@pytest.fixture(scope="session")
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture()
def clean_tables(app: FastAPI) -> Iterator[None]:
    def truncate() -> None:
        with app.state.engine.begin() as conn:
            # DELETE in dependency order: far cheaper than TRUNCATE for tiny tables
            # (TRUNCATE rewrites relation files, which is slow on Windows).
            tables = (
                "notifications", "alert_instances", "alert_rules", "anomalies",
                "retention_policies", "api_keys", "events", "services",
            )  # fmt: skip
            for table in tables:
                conn.execute(text(f"DELETE FROM {table}"))

    truncate()
    yield
    truncate()


@pytest.fixture()
def client(app: FastAPI, clean_tables: None) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def db_session(app: FastAPI, clean_tables: None) -> Iterator[Session]:
    session: Session = app.state.session_factory()
    try:
        yield session
    finally:
        session.close()
