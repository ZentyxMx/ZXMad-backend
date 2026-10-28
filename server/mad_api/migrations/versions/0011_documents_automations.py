"""Generated documents and their versions, automations and their runs, and the original text of a note
(MAD 3.0 Brain, Bloque D).

Revision ID: 0011
Revises: 0010
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("notes") as batch:
        batch.add_column(sa.Column("original", sa.Text(), nullable=True))
    op.create_table(
        "generated_documents",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("owner_id", sa.String(64), sa.ForeignKey("employees.id"), nullable=False),
        sa.Column("department_id", sa.String(64), sa.ForeignKey("departments.id"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("current_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_generated_documents_owner_id", "generated_documents", ["owner_id"])
    op.create_index("ix_generated_documents_department_id", "generated_documents", ["department_id"])
    op.create_table(
        "document_versions",
        sa.Column("document_id", sa.String(40), sa.ForeignKey("generated_documents.id"), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("path", sa.String(400), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("goal_id", sa.String(64), nullable=True),
        sa.Column("check", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
    )
    op.create_table(
        "automations",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("owner_id", sa.String(64), sa.ForeignKey("employees.id"), nullable=False),
        sa.Column("department_id", sa.String(64), sa.ForeignKey("departments.id"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("autonomy", sa.String(16), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("cron", sa.String(120), nullable=True),
        sa.Column("interval_s", sa.Integer(), nullable=True),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("next_run_at", sa.BigInteger(), nullable=True),
        sa.Column("last_run_at", sa.BigInteger(), nullable=True),
        sa.Column("last_goal_id", sa.String(64), nullable=True),
        sa.Column("webhook_hash", sa.String(64), nullable=True),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_automations_owner_id", "automations", ["owner_id"])
    op.create_index("ix_automations_department_id", "automations", ["department_id"])
    op.create_index("ix_automations_status", "automations", ["status"])
    op.create_index("ix_automations_next_run_at", "automations", ["next_run_at"])
    op.create_table(
        "automation_runs",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("automation_id", sa.String(40), sa.ForeignKey("automations.id"), nullable=False),
        sa.Column("goal_id", sa.String(64), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("at", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_automation_runs_automation_id", "automation_runs", ["automation_id"])


def downgrade() -> None:
    op.drop_table("automation_runs")
    op.drop_table("automations")
    op.drop_table("document_versions")
    op.drop_table("generated_documents")
    with op.batch_alter_table("notes") as batch:
        batch.drop_column("original")
