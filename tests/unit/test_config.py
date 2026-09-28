from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from tracelens.core.config import Environment, Settings


def make_settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, database_url="postgresql://u:p@h:5432/db", **overrides)


def test_database_url_is_pinned_to_psycopg_driver() -> None:
    assert make_settings().database_url == "postgresql+psycopg://u:p@h:5432/db"


def test_legacy_postgres_scheme_is_normalised() -> None:
    settings = Settings(_env_file=None, database_url="postgres://u:p@h/db")
    assert settings.database_url == "postgresql+psycopg://u:p@h/db"


def test_non_postgres_url_is_rejected() -> None:
    with pytest.raises(ValidationError, match="PostgreSQL"):
        Settings(_env_file=None, database_url="sqlite:///x.db")


def test_database_url_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRACELENS_DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="database_url"):
        Settings(_env_file=None)


def test_settings_read_prefixed_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRACELENS_DATABASE_URL", "postgresql://u:p@h/db")
    monkeypatch.setenv("TRACELENS_LOG_LEVEL", "debug")
    monkeypatch.setenv("TRACELENS_ENV", "production")
    monkeypatch.setenv("TRACELENS_MAX_BATCH_SIZE", "25")

    settings = Settings(_env_file=None)

    assert settings.log_level == "DEBUG"
    assert settings.env is Environment.production
    assert settings.is_production
    assert settings.max_batch_size == 25


def test_invalid_log_level_is_rejected() -> None:
    with pytest.raises(ValidationError, match="log_level"):
        make_settings(log_level="loud")


def test_default_page_size_cannot_exceed_max() -> None:
    with pytest.raises(ValidationError, match="default_page_size"):
        make_settings(default_page_size=500, max_page_size=100)
