"""add anomalies; allow anomaly_score as an alert rule metric

Revision ID: 1b136791f400
Revises: f4e4eb61a0de
Create Date: 2026-12-03 10:29:26.076005+00:00

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "1b136791f400"
down_revision: str | None = "f4e4eb61a0de"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "anomalies",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("service_id", sa.Uuid(), nullable=False),
        sa.Column("metric", sa.String(length=20), nullable=False),
        sa.Column("bucket_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("bucket_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.Column("samples", sa.Integer(), nullable=False),
        sa.Column("baseline_mean", sa.Double(), nullable=False),
        sa.Column("baseline_stddev", sa.Double(), nullable=False),
        sa.Column("baseline_buckets", sa.Integer(), nullable=False),
        sa.Column("score", sa.Double(), nullable=False),
        sa.Column(
            "detected_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "metric IN ('error_rate', 'p95_latency_ms')", name=op.f("ck_anomalies_metric_valid")
        ),
        sa.CheckConstraint("samples >= 0", name=op.f("ck_anomalies_samples_non_negative")),
        sa.CheckConstraint("score >= 0", name=op.f("ck_anomalies_score_non_negative")),
        sa.ForeignKeyConstraint(
            ["service_id"],
            ["services.id"],
            name=op.f("fk_anomalies_service_id_services"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anomalies")),
        sa.UniqueConstraint(
            "service_id", "metric", "bucket_start", name="uq_anomalies_service_metric_bucket"
        ),
    )
    op.create_index("ix_anomalies_bucket_start", "anomalies", ["bucket_start"], unique=False)
    # Alembic does not diff CHECK constraints: widen the alert-rule metric set by hand.
    op.drop_constraint(op.f("ck_alert_rules_metric_valid"), "alert_rules", type_="check")
    op.create_check_constraint(
        op.f("ck_alert_rules_metric_valid"),
        "alert_rules",
        "metric IN ('error_rate', 'p95_latency_ms', 'anomaly_score')",
    )


def downgrade() -> None:
    # Rules on the anomaly score cannot exist once the constraint is narrowed again.
    op.execute("DELETE FROM alert_rules WHERE metric = 'anomaly_score'")
    op.drop_constraint(op.f("ck_alert_rules_metric_valid"), "alert_rules", type_="check")
    op.create_check_constraint(
        op.f("ck_alert_rules_metric_valid"),
        "alert_rules",
        "metric IN ('error_rate', 'p95_latency_ms')",
    )
    op.drop_index("ix_anomalies_bucket_start", table_name="anomalies")
    op.drop_table("anomalies")
