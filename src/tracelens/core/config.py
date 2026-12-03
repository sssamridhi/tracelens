"""Environment-based application configuration.

Every setting is read from the environment (or a local ``.env`` file) with the
``TRACELENS_`` prefix. There are no hard-coded credentials: ``database_url`` is
required and must be supplied by the environment.
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_VALID_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})


class Environment(str, Enum):
    development = "development"
    test = "test"
    production = "production"


class LogFormat(str, Enum):
    json = "json"
    console = "console"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TRACELENS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "tracelens"
    env: Environment = Environment.development

    # Database
    database_url: str = Field(
        ...,
        description="SQLAlchemy URL for PostgreSQL, e.g. postgresql+psycopg://user:pass@host/db",
    )
    db_pool_size: int = Field(5, ge=1, le=100)
    db_max_overflow: int = Field(10, ge=0, le=100)
    db_echo: bool = False

    # Logging
    log_level: str = "INFO"
    log_format: LogFormat = LogFormat.json

    # Ingestion
    max_batch_size: int = Field(1000, ge=1, le=10_000)

    # Query pagination
    default_page_size: int = Field(100, ge=1)
    max_page_size: int = Field(1000, ge=1, le=10_000)

    # Metrics
    default_metrics_window_minutes: int = Field(60, ge=1, le=60 * 24 * 90)
    max_timeseries_points: int = Field(1000, ge=1, le=100_000)

    # Alerting
    alerting_enabled: bool = Field(
        True, description="Run the background alert evaluation loop inside the API process."
    )
    alert_evaluation_interval_seconds: int = Field(30, ge=1, le=3600)
    alert_webhook_timeout_seconds: float = Field(5.0, gt=0, le=60)
    alert_webhook_max_attempts: int = Field(3, ge=1, le=10)
    alert_webhook_backoff_seconds: float = Field(
        30.0, ge=0, description="Base delay before retrying a failed webhook; doubles per attempt."
    )
    max_timeline_items: int = Field(500, ge=1, le=10_000)

    # Anomaly detection (runs on the alerting tick)
    anomaly_detection_enabled: bool = True
    anomaly_bucket_minutes: int = Field(5, ge=1, le=60)
    anomaly_baseline_buckets: int = Field(
        12, ge=2, le=288, description="Preceding buckets that form the baseline."
    )
    anomaly_min_baseline_buckets: int = Field(
        6, ge=2, description="Non-empty baseline buckets required before scoring."
    )
    anomaly_min_samples: int = Field(
        20, ge=1, description="Events (or latency samples) the current bucket needs to be scored."
    )
    anomaly_score_threshold: float = Field(
        3.0, gt=0, description="Standard deviations above the baseline mean that count as a spike."
    )

    # Live event stream (WebSocket)
    redis_url: str | None = Field(
        None,
        description="redis://host:6379/0 — enables cross-replica fan-out of the live stream.",
    )
    stream_queue_size: int = Field(
        1000, ge=10, le=100_000, description="Buffered events per subscriber before dropping."
    )
    stream_heartbeat_seconds: float = Field(30.0, gt=0, le=300)

    # Retention
    retention_enabled: bool = Field(True, description="Run the scheduled purge of old events.")
    default_retention_days: int = Field(
        0, ge=0, le=3650, description="Keep events this long when no policy matches; 0 = forever."
    )
    retention_purge_interval_minutes: int = Field(60, ge=1, le=1440)
    retention_batch_size: int = Field(
        10_000, ge=100, le=1_000_000, description="Rows deleted per statement during a purge."
    )

    # OpenTelemetry tracing (off unless explicitly enabled)
    otel_enabled: bool = False
    otel_service_name: str | None = Field(
        None, description="Resource service.name; defaults to app_name."
    )
    otel_exporter_otlp_endpoint: str | None = Field(
        None,
        description="OTLP/HTTP traces endpoint, e.g. http://tempo:4318/v1/traces",
    )
    otel_console_export: bool = Field(
        False, description="Also print finished spans to stdout (development only)."
    )
    otel_sample_ratio: float = Field(1.0, ge=0.0, le=1.0)

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalise_log_level(cls, value: object) -> str:
        level = str(value).upper()
        if level not in _VALID_LOG_LEVELS:
            raise ValueError(f"log_level must be one of {sorted(_VALID_LOG_LEVELS)}")
        return level

    @field_validator("database_url")
    @classmethod
    def _normalise_database_url(cls, value: str) -> str:
        """Accept plain ``postgresql://`` URLs and pin them to the psycopg v3 driver."""
        if value.startswith("postgres://"):
            value = "postgresql://" + value[len("postgres://") :]
        if value.startswith("postgresql://"):
            value = "postgresql+psycopg://" + value[len("postgresql://") :]
        if not value.startswith("postgresql+psycopg://"):
            raise ValueError("database_url must be a PostgreSQL URL (postgresql+psycopg://...)")
        return value

    @model_validator(mode="after")
    def _check_page_sizes(self) -> Settings:
        if self.default_page_size > self.max_page_size:
            raise ValueError("default_page_size cannot exceed max_page_size")
        return self

    @model_validator(mode="after")
    def _check_anomaly_baseline(self) -> Settings:
        if self.anomaly_min_baseline_buckets > self.anomaly_baseline_buckets:
            raise ValueError("anomaly_min_baseline_buckets cannot exceed anomaly_baseline_buckets")
        return self

    @model_validator(mode="after")
    def _check_tracing(self) -> Settings:
        if self.otel_enabled and not (self.otel_exporter_otlp_endpoint or self.otel_console_export):
            raise ValueError(
                "otel_enabled requires otel_exporter_otlp_endpoint or otel_console_export"
            )
        return self

    @property
    def otel_resolved_service_name(self) -> str:
        return self.otel_service_name or self.app_name

    @property
    def is_production(self) -> bool:
        return self.env is Environment.production


def get_settings() -> Settings:
    """Build settings from the current environment.

    Not cached on purpose: the application stores its settings on ``app.state``
    at start-up, and tests construct their own instances.
    """
    return Settings()  # database_url is supplied by the environment
