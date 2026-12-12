"""phase 2 durable execution: idempotency ledger, argument-bound approvals, reservations

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12 21:10:00

Reviewed by hand:
* ``run.budget_usd/spent_usd`` widen to Numeric(12, 6): model calls cost fractions of a
  cent and reservations are settled to the micro-dollar (ADR 0012).
* New NOT NULL columns carry server defaults so existing Phase 1 rows migrate.
* Batch mode keeps the migration runnable on SQLite (tests) and PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.create_table(
        "tool_call_record",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("tool", sa.String(length=200), nullable=False),
        sa.Column("args_sha256", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("response", JSON, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["run.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "idempotency_key"),
    )
    with op.batch_alter_table("run") as batch:
        batch.alter_column(
            "budget_usd",
            existing_type=sa.Numeric(precision=10, scale=4),
            type_=sa.Numeric(precision=12, scale=6),
            existing_nullable=False,
        )
        batch.alter_column(
            "spent_usd",
            existing_type=sa.Numeric(precision=10, scale=4),
            type_=sa.Numeric(precision=12, scale=6),
            existing_nullable=False,
        )
        batch.add_column(
            sa.Column(
                "reserved_usd",
                sa.Numeric(precision=12, scale=6),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch.add_column(sa.Column("workflow_id", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("result", JSON, nullable=False, server_default=sa.text("'{}'")))
    with op.batch_alter_table("approval") as batch:
        batch.add_column(sa.Column("args_sha256", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("consumed_key", sa.String(length=200), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("approval") as batch:
        batch.drop_column("consumed_key")
        batch.drop_column("consumed_at")
        batch.drop_column("args_sha256")
    with op.batch_alter_table("run") as batch:
        batch.drop_column("result")
        batch.drop_column("workflow_id")
        batch.drop_column("reserved_usd")
        batch.alter_column(
            "spent_usd",
            existing_type=sa.Numeric(precision=12, scale=6),
            type_=sa.Numeric(precision=10, scale=4),
            existing_nullable=False,
        )
        batch.alter_column(
            "budget_usd",
            existing_type=sa.Numeric(precision=12, scale=6),
            type_=sa.Numeric(precision=10, scale=4),
            existing_nullable=False,
        )
    op.drop_table("tool_call_record")
