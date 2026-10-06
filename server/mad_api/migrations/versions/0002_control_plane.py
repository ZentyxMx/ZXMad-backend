"""Control Plane of phase 11.1: durable approvals, department usage and USD, document
provenance, hash-chained append-only audit, token expiry and idempotent goal creation.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from mad_api import audit as chain

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    op.add_column("employees", sa.Column("expires_at", sa.BigInteger(), nullable=True))
    op.add_column("employees", sa.Column("last_used_at", sa.BigInteger(), nullable=True))

    op.add_column("goals", sa.Column("idempotency_key", sa.String(100), nullable=True))
    op.create_index("ix_goals_idempotency", "goals", ["owner_id", "idempotency_key"], unique=True)

    op.add_column("documents", sa.Column("sha256", sa.String(64), nullable=False, server_default=""))
    op.add_column("documents", sa.Column("trust", sa.String(16), nullable=False, server_default="member"))

    op.add_column("daily_usage", sa.Column("usd", sa.Float(), nullable=False, server_default="0"))
    op.create_table(
        "department_usage",
        sa.Column("department_id", sa.String(64), primary_key=True),
        sa.Column("day", sa.String(10), primary_key=True),
        sa.Column("tokens", sa.BigInteger(), nullable=False),
        sa.Column("usd", sa.Float(), nullable=False),
    )

    op.create_table(
        "pending",
        sa.Column("id", sa.String(40), primary_key=True),
        sa.Column("goal_id", sa.String(64), nullable=False),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("task_id", sa.String(64), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("action_hash", sa.String(64), nullable=False),
        sa.Column("view", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
        sa.Column("expires_at", sa.BigInteger(), nullable=False),
        sa.Column("decided_at", sa.BigInteger(), nullable=True),
        sa.Column("decided_by", sa.String(64), nullable=True),
        sa.Column("answer", sa.Text(), nullable=True),
    )
    op.create_index("ix_pending_goal_id", "pending", ["goal_id"])
    op.create_index("ix_pending_owner_id", "pending", ["owner_id"])
    op.create_index("ix_pending_status", "pending", ["status"])

    # Audit: chain columns, backfilled for existing entries before the table becomes append-only.
    op.add_column("audit", sa.Column("seq", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("audit", sa.Column("actor", sa.String(64), nullable=False, server_default="mad"))
    op.add_column("audit", sa.Column("model", sa.String(200), nullable=True))
    op.add_column("audit", sa.Column("department_id", sa.String(64), nullable=False, server_default=""))
    op.add_column("audit", sa.Column("prev_hash", sa.String(64), nullable=False, server_default=""))
    op.add_column("audit", sa.Column("hash", sa.String(64), nullable=False, server_default=""))

    audit = sa.table(
        "audit",
        sa.column("id", sa.Integer),
        sa.column("goal_id", sa.String),
        sa.column("employee_id", sa.String),
        sa.column("at", sa.BigInteger),
        sa.column("kind", sa.String),
        sa.column("task_id", sa.String),
        sa.column("detail", sa.Text),
        sa.column("seq", sa.Integer),
        sa.column("prev_hash", sa.String),
        sa.column("hash", sa.String),
    )
    rows = bind.execute(sa.select(audit).order_by(audit.c.goal_id, audit.c.id)).mappings().all()
    seqs: dict[str, tuple[int, str]] = {}
    for r in rows:
        seq, prev = seqs.get(r["goal_id"], (0, chain.GENESIS))
        entry = {
            "scope": r["goal_id"],
            "seq": seq + 1,
            "at": r["at"],
            "kind": r["kind"],
            "actor": "mad",
            "model": None,
            "taskId": r["task_id"],
            "employeeId": r["employee_id"],
            "departmentId": "",
            "detail": r["detail"],
        }
        digest = chain.entry_hash(prev, entry)
        bind.execute(sa.update(audit).where(audit.c.id == r["id"]).values(seq=seq + 1, prev_hash=prev, hash=digest))
        seqs[r["goal_id"]] = (seq + 1, digest)
    op.create_index("ix_audit_scope_seq", "audit", ["goal_id", "seq"], unique=True)

    if dialect == "postgresql":
        op.execute(
            "CREATE OR REPLACE FUNCTION mad_audit_append_only() RETURNS trigger AS $$ "
            "BEGIN RAISE EXCEPTION 'audit is append-only'; END; $$ LANGUAGE plpgsql"
        )
        op.execute(
            "CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON audit "
            "FOR EACH ROW EXECUTE FUNCTION mad_audit_append_only()"
        )
    elif dialect == "sqlite":
        for event in ("UPDATE", "DELETE"):
            op.execute(
                f"CREATE TRIGGER audit_no_{event.lower()} BEFORE {event} ON audit "
                "BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END"
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS audit_append_only ON audit")
        op.execute("DROP FUNCTION IF EXISTS mad_audit_append_only()")
    elif bind.dialect.name == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS audit_no_update")
        op.execute("DROP TRIGGER IF EXISTS audit_no_delete")
    op.drop_index("ix_audit_scope_seq", "audit")
    for col in ("hash", "prev_hash", "department_id", "model", "actor", "seq"):
        op.drop_column("audit", col)
    op.drop_table("pending")
    op.drop_table("department_usage")
    op.drop_column("daily_usage", "usd")
    op.drop_column("documents", "trust")
    op.drop_column("documents", "sha256")
    op.drop_index("ix_goals_idempotency", "goals")
    op.drop_column("goals", "idempotency_key")
    op.drop_column("employees", "last_used_at")
    op.drop_column("employees", "expires_at")
