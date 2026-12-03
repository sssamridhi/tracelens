"""add alerting tables: alert_rules, alert_instances, notifications

Revision ID: f4e4eb61a0de
Revises: b7c3e9a1f2d4
Create Date: 2026-12-03 09:53:41.766254+00:00

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f4e4eb61a0de"
down_revision: str | None = "b7c3e9a1f2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "alert_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("metric", sa.String(length=20), nullable=False),
        sa.Column("threshold", sa.Double(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=True),
        sa.Column("environment", sa.String(length=50), nullable=True),
        sa.Column("route", sa.String(length=255), nullable=True),
        sa.Column("window_minutes", sa.Integer(), nullable=False),
        sa.Column("for_minutes", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("min_samples", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("webhook_url", sa.String(length=2048), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "metric IN ('error_rate', 'p95_latency_ms')", name=op.f("ck_alert_rules_metric_valid")
        ),
        sa.CheckConstraint(
            "for_minutes >= 0 AND for_minutes <= 1440",
            name=op.f("ck_alert_rules_for_minutes_range"),
        ),
        sa.CheckConstraint("min_samples >= 1", name=op.f("ck_alert_rules_min_samples_positive")),
        sa.CheckConstraint("threshold >= 0", name=op.f("ck_alert_rules_threshold_non_negative")),
        sa.CheckConstraint(
            "window_minutes >= 1 AND window_minutes <= 1440",
            name=op.f("ck_alert_rules_window_minutes_range"),
        ),
        sa.ForeignKeyConstraint(
            ["service_id"],
            ["services.id"],
            name=op.f("fk_alert_rules_service_id_services"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alert_rules")),
        sa.UniqueConstraint("name", name=op.f("uq_alert_rules_name")),
    )
    op.create_table(
        "alert_instances",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("rule_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(length=10), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_evaluated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_value", sa.Double(), nullable=True),
        sa.Column("threshold", sa.Double(), nullable=False),
        sa.Column("samples", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "state IN ('pending', 'firing', 'resolved')",
            name=op.f("ck_alert_instances_state_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["rule_id"],
            ["alert_rules.id"],
            name=op.f("fk_alert_instances_rule_id_alert_rules"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alert_instances")),
    )
    op.create_index(
        "ix_alert_instances_rule_id_started_at",
        "alert_instances",
        ["rule_id", "started_at"],
        unique=False,
    )
    op.create_index(
        "ix_alert_instances_started_at", "alert_instances", ["started_at"], unique=False
    )
    op.create_index(
        "uq_alert_instances_open_rule",
        "alert_instances",
        ["rule_id"],
        unique=True,
        postgresql_where=sa.text("state <> 'resolved'"),
    )
    op.create_table(
        "notifications",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("instance_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("url", sa.String(length=2048), nullable=False),
        sa.Column("status", sa.String(length=10), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("response_status", sa.SmallInteger(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('firing', 'resolved')", name=op.f("ck_notifications_kind_valid")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'delivered', 'failed')",
            name=op.f("ck_notifications_status_valid"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_notifications_attempts_non_negative")),
        sa.ForeignKeyConstraint(
            ["instance_id"],
            ["alert_instances.id"],
            name=op.f("fk_notifications_instance_id_alert_instances"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notifications")),
    )
    op.create_index(
        "ix_notifications_pending",
        "notifications",
        ["next_attempt_at"],
        unique=False,
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_notifications_pending",
        table_name="notifications",
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.drop_table("notifications")
    op.drop_index(
        "uq_alert_instances_open_rule",
        table_name="alert_instances",
        postgresql_where=sa.text("state <> 'resolved'"),
    )
    op.drop_index("ix_alert_instances_started_at", table_name="alert_instances")
    op.drop_index("ix_alert_instances_rule_id_started_at", table_name="alert_instances")
    op.drop_table("alert_instances")
    op.drop_table("alert_rules")
