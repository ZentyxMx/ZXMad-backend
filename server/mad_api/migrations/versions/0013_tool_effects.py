"""Side effects of the server tools per goal, so a turn that runs again never acts twice
(MAD 3.0 C1).

Revision ID: 0013
Revises: 0012
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tool_effects",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("goal_id", sa.String(64), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("tool", sa.String(40), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_tool_effects_goal_id", "tool_effects", ["goal_id"])


def downgrade() -> None:
    op.drop_table("tool_effects")
