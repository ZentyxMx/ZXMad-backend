"""Releases (P3): promotion requests with their step records, and one lock per repository
environment so two releases never deploy to the same place at once.

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "releases",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("owner_id", sa.String(64), nullable=False, index=True),
        sa.Column("department_id", sa.String(64), nullable=False, index=True),
        sa.Column("repo", sa.String(64), nullable=False),
        sa.Column("commit", sa.String(64), nullable=False),
        sa.Column("environment", sa.String(16), nullable=False),
        sa.Column("state", sa.String(20), nullable=False, index=True),
        sa.Column("idempotency_key", sa.String(100), nullable=True),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False, index=True),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_releases_idempotency", "releases", ["owner_id", "idempotency_key"], unique=True)
    op.create_table(
        "environment_locks",
        sa.Column("repo", sa.String(64), primary_key=True),
        sa.Column("environment", sa.String(16), primary_key=True),
        sa.Column("release_id", sa.String(40), nullable=False, index=True),
        sa.Column("acquired_at", sa.BigInteger(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("environment_locks")
    op.drop_index("ix_releases_idempotency", table_name="releases")
    op.drop_table("releases")
