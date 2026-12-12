"""phase 3 memory and context: provenance, review and embeddings on memory_item

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12 21:30:00

Reviewed by hand: new NOT NULL columns carry server defaults; batch mode for SQLite.
Embeddings are stored as JSON arrays from the local hashing embedder (ADR 0011); a
pgvector column replaces this when a real embedding model is configured.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
EMPTY_LIST = sa.text("'[]'")


def upgrade() -> None:
    with op.batch_alter_table("memory_item") as batch:
        batch.add_column(
            sa.Column("author", sa.String(length=200), nullable=False, server_default="")
        )
        batch.add_column(sa.Column("reviewed_by", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("flags", JSON, nullable=False, server_default=EMPTY_LIST))
        batch.add_column(sa.Column("embedding", JSON, nullable=False, server_default=EMPTY_LIST))
        batch.add_column(
            sa.Column("content_sha256", sa.String(length=64), nullable=False, server_default="")
        )


def downgrade() -> None:
    with op.batch_alter_table("memory_item") as batch:
        for column in ("content_sha256", "embedding", "flags", "reviewed_at", "reviewed_by"):
            batch.drop_column(column)
        batch.drop_column("author")
