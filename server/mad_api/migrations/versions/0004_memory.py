"""Memory (phase 11.7): employee preferences and the index of remembered answers and decisions.

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "preferences",
        sa.Column("employee_id", sa.String(64), sa.ForeignKey("employees.id"), primary_key=True),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
    )
    op.create_table(
        "memories",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("goal_id", sa.String(64), nullable=False),
        sa.Column("employee_id", sa.String(64), nullable=False),
        sa.Column("department_id", sa.String(64), nullable=False),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("chunks", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_memories_employee_id", "memories", ["employee_id"])
    op.create_index("ix_memories_department_id", "memories", ["department_id"])
    op.create_index("ix_memories_goal_id", "memories", ["goal_id"])


def downgrade() -> None:
    for ix in ("ix_memories_goal_id", "ix_memories_department_id", "ix_memories_employee_id"):
        op.drop_index(ix, "memories")
    op.drop_table("memories")
    op.drop_table("preferences")
