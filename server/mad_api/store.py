"""Multi-tenant persistence (PostgreSQL in production, SQLite on a PC and in tests) with
SQLAlchemy 2; the schema is managed by Alembic (`mad_api/migrations`).

Departments contain employees; every goal, document, approval and audit entry belongs to an
employee and a department, and every query filters by them. API tokens are stored only as
SHA-256 and expire.
"""

from __future__ import annotations

import hashlib
import secrets
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    create_engine,
    delete,
    inspect,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from . import audit as chain
from .models import Goal, now_ms

DAY_MS = 86_400_000
LAST_USED_EVERY_MS = 60_000


class Base(DeclarativeBase):
    pass


class Department(Base):
    __tablename__ = "departments"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))


class Employee(Base):
    __tablename__ = "employees"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(320), default="")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    role: Mapped[str] = mapped_column(String(16), default="member")  # member | admin
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    # None = the token never expires (tokens created before expiry existed).
    expires_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_used_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class GoalRow(Base):
    __tablename__ = "goals"
    __table_args__ = (Index("ix_goals_idempotency", "owner_id", "idempotency_key", unique=True),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("employees.id"), index=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), index=True)
    state: Mapped[str] = mapped_column(String(16), index=True)
    created_at: Mapped[int] = mapped_column(BigInteger, index=True)
    updated_at: Mapped[int] = mapped_column(BigInteger)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Only the holder of a live lease runs the goal (scale-out: several API or worker processes).
    lease_owner: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lease_until: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class AuditRow(Base):
    """Append-only (see `audit.py`). `goal_id` is the chain's scope: a goal id, or
    `kb-<department>` for knowledge base changes."""

    __tablename__ = "audit"
    __table_args__ = (Index("ix_audit_scope_seq", "goal_id", "seq", unique=True),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    goal_id: Mapped[str] = mapped_column(String(64), index=True)
    employee_id: Mapped[str] = mapped_column(String(64), index=True)
    at: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(16))
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[str] = mapped_column(Text)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    actor: Mapped[str] = mapped_column(String(64), default="mad")
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    department_id: Mapped[str] = mapped_column(String(64), default="")
    prev_hash: Mapped[str] = mapped_column(String(64), default="")
    hash: Mapped[str] = mapped_column(String(64), default="")


class DocumentRow(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), index=True)
    name: Mapped[str] = mapped_column(String(300))
    chunks: Mapped[int] = mapped_column(Integer)
    uploaded_by: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[int] = mapped_column(BigInteger)
    # Provenance: content hash and trust level ("admin" uploads are "trusted").
    sha256: Mapped[str] = mapped_column(String(64), default="")
    trust: Mapped[str] = mapped_column(String(16), default="member")


class DailyUsage(Base):
    __tablename__ = "daily_usage"
    employee_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    usd: Mapped[float] = mapped_column(Float, default=0.0)


class DepartmentUsage(Base):
    __tablename__ = "department_usage"
    department_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    usd: Mapped[float] = mapped_column(Float, default=0.0)


class PendingRow(Base):
    """An approval or a question waiting for the goal's owner. Approvals are bound to the hash
    of their action, expire, and are decided once."""

    __tablename__ = "pending"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    goal_id: Mapped[str] = mapped_column(String(64), index=True)
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(16))  # approval | question
    action_hash: Mapped[str] = mapped_column(String(64), default="")
    view: Mapped[dict[str, Any]] = mapped_column(JSON)
    # pending | approved | denied | answered | expired | cancelled
    status: Mapped[str] = mapped_column(String(16), index=True, default="pending")
    created_at: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int] = mapped_column(BigInteger)
    decided_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    answer: Mapped[str | None] = mapped_column(Text, nullable=True)


class ApiToken(Base):
    """A scoped token of one employee for MAD's MCP server (prefix `mcp_`). Stored as SHA-256."""

    __tablename__ = "api_tokens"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    employee_id: Mapped[str] = mapped_column(ForeignKey("employees.id"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    scopes: Mapped[list[str]] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    expires_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_used_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class Preferences(Base):
    __tablename__ = "preferences"
    employee_id: Mapped[str] = mapped_column(ForeignKey("employees.id"), primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class MemoryRow(Base):
    """An answer or decision remembered in the memory index (phase 11.7). `scope` is `me` (only
    its employee) or `department` (a decision shared with the department)."""

    __tablename__ = "memories"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    goal_id: Mapped[str] = mapped_column(String(64), index=True)
    employee_id: Mapped[str] = mapped_column(String(64), index=True)
    department_id: Mapped[str] = mapped_column(String(64), index=True)
    scope: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(200))
    chunks: Mapped[int] = mapped_column(Integer)
    provenance: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, server_default="{}")
    created_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)


class DepartmentPolicyRow(Base):
    __tablename__ = "department_policies"
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=now_ms)
    updated_by: Mapped[str] = mapped_column(String(64))


class GoalCommandRow(Base):
    """A command for a goal that runs in another process (cancel the goal or one task). Its
    lease holder applies it on its next heartbeat."""

    __tablename__ = "goal_commands"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    goal_id: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(24))  # cancel | cancel_task | pause | resume
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(BigInteger)
    done_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)


class ReleaseRow(Base):
    """A request to promote one commit of a repository up to an environment (releases.py).
    `data` keeps the promotion chain, each step's record and the outcome."""

    __tablename__ = "releases"
    __table_args__ = (Index("ix_releases_idempotency", "owner_id", "idempotency_key", unique=True),)
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    department_id: Mapped[str] = mapped_column(String(64), index=True)
    repo: Mapped[str] = mapped_column(String(64))
    commit: Mapped[str] = mapped_column(String(64))
    environment: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(String(20), index=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger, index=True)
    updated_at: Mapped[int] = mapped_column(BigInteger)


class EnvironmentLockRow(Base):
    """One release at a time per repository environment, across every API process."""

    __tablename__ = "environment_locks"
    repo: Mapped[str] = mapped_column(String(64), primary_key=True)
    environment: Mapped[str] = mapped_column(String(16), primary_key=True)
    release_id: Mapped[str] = mapped_column(String(40), index=True)
    acquired_at: Mapped[int] = mapped_column(BigInteger)


class ObservationRow(Base):
    """The last passive health observation of a dependency (e.g. `media.image`), shared by every
    process. Written when a real invocation finishes; never by a probe that calls a provider."""

    __tablename__ = "health_observations"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    checked_at: Mapped[int] = mapped_column(BigInteger)
    valid_until: Mapped[int] = mapped_column(BigInteger)


class NoteRow(Base):
    """An employee's note (MAD 3.0 Notes Engine). Only its owner reads or changes it; `goal_id` is the
    run that wrote it, when a tool did. `body` is the text as written, never rewritten silently."""

    __tablename__ = "notes"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("employees.id"), index=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    # The text as first written (a dictation's transcript, a tool's note): edits change `body` only.
    original: Mapped[str | None] = mapped_column(Text, nullable=True)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    origin: Mapped[str] = mapped_column(String(16))  # user | tool
    goal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)


class TodoRow(Base):
    """An employee's own task (MAD 3.0 Tasks Engine), not a goal's agent task."""

    __tablename__ = "todos"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("employees.id"), index=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    detail: Mapped[str] = mapped_column(Text, default="")
    due: Mapped[str | None] = mapped_column(String(10), nullable=True)  # YYYY-MM-DD
    priority: Mapped[str] = mapped_column(String(8))  # low | normal | high
    status: Mapped[str] = mapped_column(String(8), index=True)  # open | done
    origin: Mapped[str] = mapped_column(String(16))
    goal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)


class GeneratedDocumentRow(Base):
    """A file MAD generated (Document Engine), not a knowledge-base document."""

    __tablename__ = "generated_documents"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("employees.id"), index=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    format: Mapped[str] = mapped_column(String(8))
    current_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)


class DocumentVersionRow(Base):
    __tablename__ = "document_versions"
    document_id: Mapped[str] = mapped_column(ForeignKey("generated_documents.id"), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    path: Mapped[str] = mapped_column(String(400))
    sha256: Mapped[str] = mapped_column(String(64))
    size: Mapped[int] = mapped_column(BigInteger)
    goal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # What reopening the file found (pages, paragraphs, sheets, slides…).
    check: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[int] = mapped_column(BigInteger)


class AutomationRow(Base):
    """A recurring or triggered instruction (Automation Engine). A run is an ordinary goal of its
    owner, created by the scheduler or a trigger; nothing waits in memory between runs."""

    __tablename__ = "automations"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("employees.id"), index=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    instruction: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(16))  # chat | documents
    autonomy: Mapped[str | None] = mapped_column(String(16), nullable=True)
    kind: Mapped[str] = mapped_column(String(16))  # cron | interval | manual | webhook
    cron: Mapped[str | None] = mapped_column(String(120), nullable=True)
    interval_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    timezone: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), index=True)  # active | paused
    next_run_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    last_run_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_goal_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    webhook_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger)


class AutomationRunRow(Base):
    __tablename__ = "automation_runs"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    automation_id: Mapped[str] = mapped_column(ForeignKey("automations.id"), index=True)
    goal_id: Mapped[str] = mapped_column(String(64))
    trigger: Mapped[str] = mapped_column(String(16))  # schedule | manual | webhook
    at: Mapped[int] = mapped_column(BigInteger)


class IntegrationRow(Base):
    """One employee's connection to a service (Integration Hub). Its secret lives encrypted in
    `integration_credentials`, never here."""

    __tablename__ = "integrations"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("employees.id"), index=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    site: Mapped[str | None] = mapped_column(String(200), nullable=True)
    account: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="connected")  # connected | error
    last_check_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[int] = mapped_column(BigInteger)
    updated_at: Mapped[int] = mapped_column(BigInteger, default=0)


class IntegrationCredentialRow(Base):
    """AES-GCM ciphertext of an integration's secret, bound to the integration id (integrations.py)."""

    __tablename__ = "integration_credentials"
    integration_id: Mapped[str] = mapped_column(ForeignKey("integrations.id"), primary_key=True)
    nonce: Mapped[str] = mapped_column(String(32))
    ciphertext: Mapped[str] = mapped_column(Text)
    key_id: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[int] = mapped_column(BigInteger)


class ToolEffectRow(Base):
    """What a side-effecting server tool did in a goal (MAD 3.0 C1). The key is the goal, the tool and
    its exact arguments: when a turn runs again (a restart, a retry) the same call returns this result
    instead of acting twice."""

    __tablename__ = "tool_effects"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    goal_id: Mapped[str] = mapped_column(String(64), index=True)
    owner_id: Mapped[str] = mapped_column(String(64))
    tool: Mapped[str] = mapped_column(String(40))
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(BigInteger)


class RateHit(Base):
    """Requests per key and minute, shared by every API process (`MAD_RATE_LIMIT_SHARED`)."""

    __tablename__ = "rate_hits"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    window: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    count: Mapped[int] = mapped_column(Integer)


ACTIVE_STATES = ("planning", "running", "paused", "synthesizing", "verifying")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def new_token() -> str:
    return f"mad_{secrets.token_urlsafe(32)}"


class Store:
    def __init__(self, url: str):
        kwargs: dict[str, Any] = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
        self.engine = create_engine(url, **kwargs)
        self.session = sessionmaker(self.engine, expire_on_commit=False)
        self._audit_lock = threading.Lock()

    def migrate(self) -> None:
        """Brings the schema to the latest migration. A database created before migrations
        existed (tables but no `alembic_version`) is first stamped at the initial revision."""
        from alembic import command
        from alembic.config import Config

        cfg = Config()
        cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
        with self.engine.begin() as conn:
            cfg.attributes["connection"] = conn
            tables = set(inspect(conn).get_table_names())
            if "goals" in tables and "alembic_version" not in tables:
                command.stamp(cfg, "0001")
            command.upgrade(cfg, "head")

    # Kept for callers and tests that create a fresh database.
    create_all = migrate

    # ---- people ---------------------------------------------------------------------------

    def create_department(self, name: str) -> Department:
        """Returns the department with that name, creating it the first time."""
        with self.session.begin() as s:
            existing = s.scalars(select(Department).where(Department.name == name)).first()
            if existing is not None:
                return existing
            dept = Department(id=f"d-{uuid.uuid4().hex[:10]}", name=name)
            s.add(dept)
            return dept

    def create_employee(
        self, department_id: str, name: str, email: str = "", role: str = "member", ttl_days: int = 0
    ) -> tuple[Employee, str]:
        """Returns the employee and its token. The token is shown once and never stored."""
        token = new_token()
        with self.session.begin() as s:
            if s.get(Department, department_id) is None:
                raise ValueError("unknown department")
            emp = Employee(
                id=f"e-{uuid.uuid4().hex[:10]}",
                department_id=department_id,
                name=name,
                email=email,
                token_hash=hash_token(token),
                role=role,
                expires_at=now_ms() + ttl_days * DAY_MS if ttl_days > 0 else None,
            )
            s.add(emp)
            return emp, token

    def employee_by_token(self, token: str) -> Employee | None:
        if not token.startswith("mad_") or len(token) > 200:
            return None
        now = now_ms()
        with self.session.begin() as s:
            emp = s.scalar(select(Employee).where(Employee.token_hash == hash_token(token)))
            if emp is None or not emp.active or (emp.expires_at is not None and emp.expires_at <= now):
                return None
            if emp.last_used_at is None or now - emp.last_used_at > LAST_USED_EVERY_MS:
                emp.last_used_at = now
            return emp

    def employee(self, employee_id: str) -> Employee | None:
        with self.session() as s:
            return s.get(Employee, employee_id)

    def employees(self, department_id: str | None = None) -> list[Employee]:
        with self.session() as s:
            q = select(Employee).order_by(Employee.created_at)
            if department_id:
                q = q.where(Employee.department_id == department_id)
            return list(s.scalars(q))

    def set_active(self, employee_id: str, active: bool) -> bool:
        with self.session.begin() as s:
            emp = s.get(Employee, employee_id)
            if emp is None:
                return False
            emp.active = active
            return True

    def set_role(self, employee_id: str, role: str) -> bool:
        if role not in ("member", "admin"):
            raise ValueError("role must be member or admin")
        with self.session.begin() as s:
            emp = s.get(Employee, employee_id)
            if emp is None:
                return False
            emp.role = role
            return True

    def rotate_token(self, employee_id: str, ttl_days: int = 0) -> str | None:
        """Replaces the employee's token (the old one stops working at once)."""
        token = new_token()
        with self.session.begin() as s:
            emp = s.get(Employee, employee_id)
            if emp is None:
                return None
            emp.token_hash = hash_token(token)
            emp.expires_at = now_ms() + ttl_days * DAY_MS if ttl_days > 0 else None
            emp.active = True
            return token

    # ---- scoped API tokens (MCP server) --------------------------------------------------

    def create_api_token(self, employee_id: str, name: str, scopes: list[str], ttl_days: int) -> tuple[ApiToken, str]:
        """Returns the token row and the token, shown once."""
        token = f"mcp_{secrets.token_urlsafe(32)}"
        with self.session.begin() as s:
            if s.get(Employee, employee_id) is None:
                raise ValueError("unknown employee")
            row = ApiToken(
                id=f"t-{uuid.uuid4().hex[:12]}",
                employee_id=employee_id,
                name=name[:100],
                token_hash=hash_token(token),
                scopes=sorted(set(scopes)),
                created_at=now_ms(),
                expires_at=now_ms() + ttl_days * DAY_MS if ttl_days > 0 else None,
            )
            s.add(row)
            return row, token

    def api_token(self, token: str) -> tuple[Employee, list[str]] | None:
        """The employee and scopes of a valid `mcp_` token (not revoked, not expired, employee
        active and with a valid token of their own)."""
        if not token.startswith("mcp_") or len(token) > 200:
            return None
        now = now_ms()
        with self.session.begin() as s:
            row = s.scalar(select(ApiToken).where(ApiToken.token_hash == hash_token(token)))
            if row is None or row.revoked or (row.expires_at is not None and row.expires_at <= now):
                return None
            emp = s.get(Employee, row.employee_id)
            if emp is None or not emp.active or (emp.expires_at is not None and emp.expires_at <= now):
                return None
            if row.last_used_at is None or now - row.last_used_at > LAST_USED_EVERY_MS:
                row.last_used_at = now
            return emp, list(row.scopes)

    def api_tokens_of(self, employee_id: str) -> list[ApiToken]:
        with self.session() as s:
            return list(
                s.scalars(select(ApiToken).where(ApiToken.employee_id == employee_id).order_by(ApiToken.created_at))
            )

    def revoke_api_token(self, employee_id: str, token_id: str) -> bool:
        with self.session.begin() as s:
            row = s.get(ApiToken, token_id)
            if row is None or row.employee_id != employee_id:
                return False
            row.revoked = True
            return True

    def department(self, department_id: str) -> Department | None:
        with self.session() as s:
            return s.get(Department, department_id)

    def departments(self) -> list[Department]:
        with self.session() as s:
            return list(s.scalars(select(Department).order_by(Department.name)))

    # ---- goals ----------------------------------------------------------------------------

    def save_goal(self, goal: Goal, idempotency_key: str | None = None) -> None:
        data = goal.model_dump(by_alias=True, mode="json")
        with self.session.begin() as s:
            row = s.get(GoalRow, goal.id)
            if row is None:
                s.add(
                    GoalRow(
                        id=goal.id,
                        owner_id=goal.owner_id,
                        department_id=goal.department_id,
                        state=goal.state,
                        created_at=goal.created_at,
                        updated_at=goal.updated_at,
                        data=data,
                        idempotency_key=idempotency_key,
                    )
                )
            else:
                row.state, row.updated_at, row.data = goal.state, goal.updated_at, data

    def goal_by_idempotency(self, owner_id: str, key: str) -> str | None:
        with self.session() as s:
            return s.scalar(select(GoalRow.id).where(GoalRow.owner_id == owner_id, GoalRow.idempotency_key == key))

    def load_goal(self, goal_id: str) -> Goal | None:
        with self.session() as s:
            row = s.get(GoalRow, goal_id)
            return Goal.model_validate(row.data) if row else None

    def goals_of(self, employee_id: str, limit: int = 200) -> list[Goal]:
        with self.session() as s:
            rows = s.scalars(
                select(GoalRow).where(GoalRow.owner_id == employee_id).order_by(GoalRow.created_at.desc()).limit(limit)
            ).all()
            return [Goal.model_validate(r.data) for r in rows]

    def active_goals(self) -> list[Goal]:
        with self.session() as s:
            rows = s.scalars(select(GoalRow).where(GoalRow.state.in_(ACTIVE_STATES))).all()
            return [Goal.model_validate(r.data) for r in rows]

    # ---- leases (one runner per goal) ------------------------------------------------------

    def claim_goal(self, goal_id: str, owner: str, ttl_ms: int) -> tuple[bool, str | None]:
        """Takes the goal's lease when it is free, expired or already ours (one atomic UPDATE, so
        two processes can never both win). Returns whether it was taken and the previous holder."""
        now = now_ms()
        with self.session.begin() as s:
            previous = s.scalar(select(GoalRow.lease_owner).where(GoalRow.id == goal_id))
            won = s.execute(
                update(GoalRow)
                .where(
                    GoalRow.id == goal_id,
                    (GoalRow.lease_owner.is_(None)) | (GoalRow.lease_owner == owner) | (GoalRow.lease_until < now),
                )
                .values(lease_owner=owner, lease_until=now + ttl_ms)
            ).rowcount
        return won == 1, previous

    def renew_leases(self, owner: str, goal_ids: list[str], ttl_ms: int) -> set[str]:
        """Extends our leases; returns the goals we still hold (a lease is only lost when this
        process stalled for longer than its TTL)."""
        if not goal_ids:
            return set()
        with self.session.begin() as s:
            s.execute(
                update(GoalRow)
                .where(GoalRow.id.in_(goal_ids), GoalRow.lease_owner == owner)
                .values(lease_until=now_ms() + ttl_ms)
            )
            held = s.scalars(select(GoalRow.id).where(GoalRow.id.in_(goal_ids), GoalRow.lease_owner == owner)).all()
        return set(held)

    def release_goal(self, goal_id: str, owner: str) -> None:
        with self.session.begin() as s:
            s.execute(
                update(GoalRow)
                .where(GoalRow.id == goal_id, GoalRow.lease_owner == owner)
                .values(lease_owner=None, lease_until=None)
            )

    def lease_of(self, goal_id: str) -> str | None:
        """The holder of the goal's live lease (None when it is free or expired)."""
        with self.session() as s:
            row = s.execute(select(GoalRow.lease_owner, GoalRow.lease_until).where(GoalRow.id == goal_id)).first()
        if row is None or row[0] is None or (row[1] or 0) < now_ms():
            return None
        return row[0]

    def claimable_goals(self, owner: str, limit: int) -> list[str]:
        """Active goals nobody holds (new ones from API processes, or orphans of a process that
        died), oldest first."""
        now = now_ms()
        with self.session() as s:
            return list(
                s.scalars(
                    select(GoalRow.id)
                    .where(
                        GoalRow.state.in_(ACTIVE_STATES),
                        (GoalRow.lease_owner.is_(None)) | (GoalRow.lease_until < now) | (GoalRow.lease_owner == owner),
                    )
                    .order_by(GoalRow.created_at)
                    .limit(limit)
                ).all()
            )

    # ---- side effects of server tools (MAD 3.0 C1) --------------------------------------------

    def tool_effect(self, key: str, owner_id: str) -> dict[str, Any] | None:
        with self.session() as s:
            row = s.get(ToolEffectRow, key)
            return row.result if row is not None and row.owner_id == owner_id else None

    def record_tool_effect(self, key: str, goal_id: str, owner_id: str, tool: str, result: dict[str, Any]) -> None:
        try:
            with self.session.begin() as s:
                s.add(
                    ToolEffectRow(
                        key=key, goal_id=goal_id, owner_id=owner_id, tool=tool, result=result, created_at=now_ms()
                    )
                )
        except IntegrityError:
            pass  # recorded by a concurrent run of the same turn: the first result stands

    # ---- commands for goals running elsewhere ----------------------------------------------

    def add_command(self, goal_id: str, kind: str, by: str, task_id: str | None = None) -> None:
        with self.session.begin() as s:
            s.add(GoalCommandRow(goal_id=goal_id, kind=kind, task_id=task_id, by=by, created_at=now_ms()))

    def take_commands(self, goal_ids: list[str]) -> list[GoalCommandRow]:
        """Open commands for these goals, marked as done (each one is applied once)."""
        if not goal_ids:
            return []
        with self.session.begin() as s:
            rows = list(
                s.scalars(
                    select(GoalCommandRow)
                    .where(GoalCommandRow.goal_id.in_(goal_ids), GoalCommandRow.done_at.is_(None))
                    .order_by(GoalCommandRow.id)
                ).all()
            )
            for r in rows:
                r.done_at = now_ms()
            return rows

    # ---- releases (P3) ----------------------------------------------------------------------

    def create_release(self, row: dict[str, Any]) -> tuple[ReleaseRow, bool]:
        """Stores a new release, or returns the one this owner created with the same idempotency
        key. The flag tells whether it is new."""
        key = row.get("idempotency_key")
        if key:
            with self.session() as s:
                found = s.scalars(
                    select(ReleaseRow).where(ReleaseRow.owner_id == row["owner_id"], ReleaseRow.idempotency_key == key)
                ).first()
                if found is not None:
                    return found, False
        try:
            with self.session.begin() as s:
                created = ReleaseRow(**row, created_at=now_ms(), updated_at=now_ms())
                s.add(created)
            return created, True
        except IntegrityError:
            with self.session() as s:
                found = s.scalars(
                    select(ReleaseRow).where(ReleaseRow.owner_id == row["owner_id"], ReleaseRow.idempotency_key == key)
                ).first()
            if found is None:
                raise
            return found, False

    def save_release(self, release_id: str, state: str, data: dict[str, Any]) -> None:
        with self.session.begin() as s:
            row = s.get(ReleaseRow, release_id)
            if row is not None:
                row.state, row.data, row.updated_at = state, data, now_ms()

    def release(self, release_id: str) -> ReleaseRow | None:
        with self.session() as s:
            return s.get(ReleaseRow, release_id)

    def releases_of(self, owner_id: str, limit: int = 50) -> list[ReleaseRow]:
        with self.session() as s:
            return list(
                s.scalars(
                    select(ReleaseRow)
                    .where(ReleaseRow.owner_id == owner_id)
                    .order_by(ReleaseRow.created_at.desc())
                    .limit(limit)
                )
            )

    def releases_of_repo(self, repo: str, limit: int = 200) -> list[ReleaseRow]:
        with self.session() as s:
            return list(
                s.scalars(
                    select(ReleaseRow)
                    .where(ReleaseRow.repo == repo)
                    .order_by(ReleaseRow.created_at.desc(), ReleaseRow.updated_at.desc())
                    .limit(limit)
                )
            )

    def releases_in(self, states: tuple[str, ...]) -> list[ReleaseRow]:
        with self.session() as s:
            return list(s.scalars(select(ReleaseRow).where(ReleaseRow.state.in_(states))))

    def lock_environments(self, repo: str, environments: list[str], release_id: str) -> bool:
        """All or nothing: False when another release holds any of them."""
        try:
            with self.session.begin() as s:
                for env in environments:
                    s.add(EnvironmentLockRow(repo=repo, environment=env, release_id=release_id, acquired_at=now_ms()))
            return True
        except IntegrityError:
            return False

    def unlock_environments(self, release_id: str) -> None:
        with self.session.begin() as s:
            s.execute(delete(EnvironmentLockRow).where(EnvironmentLockRow.release_id == release_id))

    # ---- shared health observations ---------------------------------------------------------

    def save_observation(self, key: str, status: str, checked_at: int, valid_until: int) -> None:
        """Keeps the newest observation per key (an older one arriving late never wins)."""
        with self.session.begin() as s:
            row = s.get(ObservationRow, key)
            if row is None:
                s.add(ObservationRow(key=key, status=status, checked_at=checked_at, valid_until=valid_until))
            elif checked_at >= row.checked_at:
                row.status, row.checked_at, row.valid_until = status, checked_at, valid_until

    def observations(self, prefix: str) -> list[ObservationRow]:
        with self.session() as s:
            return list(s.scalars(select(ObservationRow).where(ObservationRow.key.startswith(prefix))))

    # ---- shared request limit ---------------------------------------------------------------

    def hit(self, key: str, per_min: int) -> bool:
        """Counts one request in the current minute; False when the key is over its limit."""
        window = now_ms() // 60_000
        for _ in range(3):
            try:
                with self.session.begin() as s:
                    n = s.execute(
                        update(RateHit)
                        .where(RateHit.key == key, RateHit.window == window)
                        .values(count=RateHit.count + 1)
                    ).rowcount
                    if n == 0:
                        s.add(RateHit(key=key, window=window, count=1))
                        s.flush()
                    count = s.scalar(select(RateHit.count).where(RateHit.key == key, RateHit.window == window))
                    s.execute(delete(RateHit).where(RateHit.key == key, RateHit.window < window))
                return (count or 0) <= per_min
            except IntegrityError:
                continue  # another process created the row first: count on top of it
        return False

    def delete_goal(self, goal_id: str) -> None:
        """Deletes the goal's content; its audit chain stays."""
        with self.session.begin() as s:
            row = s.get(GoalRow, goal_id)
            if row is not None:
                s.delete(row)

    # ---- audit ----------------------------------------------------------------------------

    def audit(
        self,
        scope: str,
        employee_id: str,
        kind: str,
        task_id: str | None,
        detail: str,
        *,
        actor: str = "mad",
        model: str | None = None,
        department_id: str = "",
    ) -> dict[str, Any]:
        """Appends one entry to the scope's chain and returns it."""
        for attempt in range(3):
            try:
                with self._audit_lock, self.session.begin() as s:
                    last = s.scalars(
                        select(AuditRow).where(AuditRow.goal_id == scope).order_by(AuditRow.seq.desc()).limit(1)
                    ).first()
                    entry: dict[str, Any] = {
                        "scope": scope,
                        "seq": (last.seq if last else 0) + 1,
                        "at": now_ms(),
                        "kind": kind,
                        "actor": actor,
                        "model": model,
                        "taskId": task_id,
                        "employeeId": employee_id,
                        "departmentId": department_id,
                        "detail": chain.clip(detail),
                    }
                    entry["prevHash"] = last.hash if last else chain.GENESIS
                    entry["hash"] = chain.entry_hash(entry["prevHash"], entry)
                    s.add(
                        AuditRow(
                            goal_id=scope,
                            employee_id=employee_id,
                            at=entry["at"],
                            kind=kind,
                            task_id=task_id,
                            detail=entry["detail"],
                            seq=entry["seq"],
                            actor=actor,
                            model=model,
                            department_id=department_id,
                            prev_hash=entry["prevHash"],
                            hash=entry["hash"],
                        )
                    )
                return entry
            except IntegrityError:
                # Another process appended the same seq; retry on top of it.
                if attempt == 2:
                    raise
        raise RuntimeError("unreachable")

    def audit_of(self, scope: str) -> list[dict[str, Any]]:
        with self.session() as s:
            rows = s.scalars(select(AuditRow).where(AuditRow.goal_id == scope).order_by(AuditRow.seq)).all()
            return [
                {
                    "scope": r.goal_id,
                    "seq": r.seq,
                    "at": r.at,
                    "kind": r.kind,
                    "actor": r.actor,
                    "model": r.model,
                    "taskId": r.task_id,
                    "employeeId": r.employee_id,
                    "departmentId": r.department_id,
                    "detail": r.detail,
                    "prevHash": r.prev_hash,
                    "hash": r.hash,
                }
                for r in rows
            ]

    # ---- approvals and questions ----------------------------------------------------------

    def open_pending(
        self,
        pid: str,
        goal_id: str,
        owner_id: str,
        task_id: str | None,
        kind: str,
        view: dict[str, Any],
        expires_at: int,
        action_hash: str = "",
    ) -> None:
        with self.session.begin() as s:
            s.add(
                PendingRow(
                    id=pid,
                    goal_id=goal_id,
                    owner_id=owner_id,
                    task_id=task_id,
                    kind=kind,
                    action_hash=action_hash,
                    view=view,
                    status="pending",
                    created_at=now_ms(),
                    expires_at=expires_at,
                )
            )

    def decide_pending(self, pid: str, owner_id: str, status: str, answer: str | None = None) -> bool:
        """Decides a pending item once: only its owner, only while pending and not expired."""
        now = now_ms()
        with self.session.begin() as s:
            result = s.execute(
                update(PendingRow)
                .where(
                    PendingRow.id == pid,
                    PendingRow.owner_id == owner_id,
                    PendingRow.status == "pending",
                    PendingRow.expires_at > now,
                )
                .values(status=status, decided_at=now, decided_by=owner_id, answer=answer)
            )
            return result.rowcount == 1

    def close_pending(self, pid: str, status: str) -> None:
        """Expires or cancels an item that is still pending (no-op once decided)."""
        with self.session.begin() as s:
            s.execute(
                update(PendingRow)
                .where(PendingRow.id == pid, PendingRow.status == "pending")
                .values(status=status, decided_at=now_ms())
            )

    def close_pending_of_goal(self, goal_id: str, status: str) -> list[str]:
        with self.session.begin() as s:
            ids = list(
                s.scalars(select(PendingRow.id).where(PendingRow.goal_id == goal_id, PendingRow.status == "pending"))
            )
            if ids:
                s.execute(update(PendingRow).where(PendingRow.id.in_(ids)).values(status=status, decided_at=now_ms()))
            return ids

    def pending_item(self, pid: str) -> PendingRow | None:
        with self.session() as s:
            return s.get(PendingRow, pid)

    def pending_of(self, owner_id: str) -> list[PendingRow]:
        with self.session() as s:
            return list(
                s.scalars(
                    select(PendingRow)
                    .where(
                        PendingRow.owner_id == owner_id,
                        PendingRow.status == "pending",
                        PendingRow.expires_at > now_ms(),
                    )
                    .order_by(PendingRow.created_at)
                )
            )

    def approvals_of_goal(self, goal_id: str, owner_id: str, limit: int = 501) -> list[PendingRow]:
        """Closed and pending approval receipts, scoped by both owner and goal."""
        with self.session() as s:
            return list(
                s.scalars(
                    select(PendingRow)
                    .where(
                        PendingRow.goal_id == goal_id,
                        PendingRow.owner_id == owner_id,
                        PendingRow.kind == "approval",
                    )
                    .order_by(PendingRow.created_at.desc(), PendingRow.id)
                    .limit(limit)
                )
            )

    def client_calls_of(self, goal_id: str, owner_id: str, limit: int = 128) -> list[PendingRow]:
        """Execution receipts, including closed calls, scoped to this employee and goal."""
        with self.session() as s:
            rows = list(
                s.scalars(
                    select(PendingRow)
                    .where(PendingRow.goal_id == goal_id, PendingRow.owner_id == owner_id, PendingRow.kind == "client")
                    .order_by(PendingRow.created_at.desc(), PendingRow.id)
                    .limit(limit)
                )
            )
            return list(reversed(rows))

    # ---- governance (phase 11.8) --------------------------------------------------------------

    def department_policy(self, department_id: str) -> dict[str, Any]:
        with self.session() as s:
            row = s.get(DepartmentPolicyRow, department_id)
            return dict(row.data) if row else {}

    def set_department_policy(self, department_id: str, data: dict[str, Any], by: str) -> None:
        with self.session.begin() as s:
            row = s.get(DepartmentPolicyRow, department_id)
            if row is None:
                s.add(DepartmentPolicyRow(department_id=department_id, data=data, updated_at=now_ms(), updated_by=by))
            else:
                row.data, row.updated_at, row.updated_by = data, now_ms(), by

    # ---- memory (phase 11.7) ------------------------------------------------------------------

    def preferences(self, employee_id: str) -> dict[str, Any]:
        with self.session() as s:
            row = s.get(Preferences, employee_id)
            return dict(row.data) if row else {}

    def set_preferences(self, employee_id: str, data: dict[str, Any]) -> dict[str, Any]:
        with self.session.begin() as s:
            row = s.get(Preferences, employee_id)
            if row is None:
                s.add(Preferences(employee_id=employee_id, data=data, updated_at=now_ms()))
            else:
                row.data, row.updated_at = data, now_ms()
        return data

    def add_memory(
        self,
        goal_id: str,
        employee_id: str,
        department_id: str,
        scope: str,
        title: str,
        chunks: int,
        *,
        provenance: dict[str, Any] | None = None,
    ) -> MemoryRow:
        row = MemoryRow(
            id=f"m-{uuid.uuid4().hex[:12]}",
            goal_id=goal_id,
            employee_id=employee_id,
            department_id=department_id,
            scope=scope,
            title=title[:200],
            chunks=chunks,
            provenance=provenance or {},
            created_at=now_ms(),
        )
        with self.session.begin() as s:
            s.add(row)
        return row

    def memories_of(self, employee_id: str, department_id: str) -> list[MemoryRow]:
        """The employee's own memories and their department's shared decisions."""
        with self.session() as s:
            return list(
                s.scalars(
                    select(MemoryRow)
                    .where(
                        (MemoryRow.employee_id == employee_id)
                        | ((MemoryRow.department_id == department_id) & (MemoryRow.scope == "department"))
                    )
                    .order_by(MemoryRow.created_at.desc())
                )
            )

    def memories_in_department(self, department_id: str) -> list[MemoryRow]:
        """Every memory of the department: its employees' own ones and the shared decisions."""
        with self.session() as s:
            return list(s.scalars(select(MemoryRow).where(MemoryRow.department_id == department_id)))

    def memory(self, memory_id: str) -> MemoryRow | None:
        with self.session() as s:
            return s.get(MemoryRow, memory_id)

    def memories_of_goal(self, goal_id: str) -> list[MemoryRow]:
        with self.session() as s:
            return list(s.scalars(select(MemoryRow).where(MemoryRow.goal_id == goal_id)))

    def delete_memory(self, memory_id: str) -> None:
        with self.session.begin() as s:
            row = s.get(MemoryRow, memory_id)
            if row is not None:
                s.delete(row)

    def revoke_memory(self, memory_id: str) -> None:
        """Make residual Qdrant chunks unreadable before attempting external deletion."""
        with self.session.begin() as s:
            row = s.get(MemoryRow, memory_id)
            if row is not None:
                row.provenance = {**row.provenance, "revoked": True}

    # ---- documents and usage ------------------------------------------------------------------

    @staticmethod
    def document_id(department_id: str, name: str) -> str:
        return f"doc-{hashlib.sha256(f'{department_id}/{name}'.encode()).hexdigest()[:16]}"

    def upsert_document(
        self, department_id: str, name: str, chunks: int, uploaded_by: str, sha256: str = "", trust: str = "member"
    ) -> str:
        doc_id = self.document_id(department_id, name)
        with self.session.begin() as s:
            row = s.get(DocumentRow, doc_id)
            if row is None:
                s.add(
                    DocumentRow(
                        id=doc_id,
                        department_id=department_id,
                        name=name,
                        chunks=chunks,
                        uploaded_by=uploaded_by,
                        updated_at=now_ms(),
                        sha256=sha256,
                        trust=trust,
                    )
                )
            else:
                row.chunks, row.uploaded_by, row.updated_at = chunks, uploaded_by, now_ms()
                if sha256:
                    row.sha256, row.trust = sha256, trust
        return doc_id

    def document(self, department_id: str, doc_id: str) -> DocumentRow | None:
        with self.session() as s:
            row = s.get(DocumentRow, doc_id)
            return row if row is not None and row.department_id == department_id else None

    def documents_of(self, department_id: str) -> list[DocumentRow]:
        with self.session() as s:
            return list(
                s.scalars(
                    select(DocumentRow).where(DocumentRow.department_id == department_id).order_by(DocumentRow.name)
                )
            )

    def delete_document(self, department_id: str, doc_id: str) -> bool:
        with self.session.begin() as s:
            row = s.get(DocumentRow, doc_id)
            if row is None or row.department_id != department_id:
                return False
            s.delete(row)
            return True

    def add_usage(self, employee_id: str, department_id: str | None, tokens: int, usd: float) -> None:
        """Adds to today's counters with SQL increments, so processes spending at the same time
        never lose each other's usage (the department limit is a hard one)."""
        tokens, usd, day = max(0, tokens), max(0.0, usd), today()
        rows: list[tuple[Any, dict[str, str]]] = [(DailyUsage, {"employee_id": employee_id, "day": day})]
        if department_id:
            rows.append((DepartmentUsage, {"department_id": department_id, "day": day}))
        for _ in range(3):
            try:
                with self.session.begin() as s:  # one transaction for both counters
                    for table, key in rows:
                        cond = [getattr(table, k) == v for k, v in key.items()]
                        n = s.execute(
                            update(table).where(*cond).values(tokens=table.tokens + tokens, usd=table.usd + usd)
                        ).rowcount
                        if n == 0:
                            s.add(table(**key, tokens=tokens, usd=usd))
                            s.flush()
                return
            except IntegrityError:
                continue  # created by another process meanwhile: increment it
        raise RuntimeError("could not record usage")

    def usage_today(self, employee_id: str) -> tuple[int, float]:
        with self.session() as s:
            row = s.get(DailyUsage, (employee_id, today()))
            return (row.tokens, row.usd) if row else (0, 0.0)

    def department_usage_today(self, department_id: str) -> tuple[int, float]:
        with self.session() as s:
            row = s.get(DepartmentUsage, (department_id, today()))
            return (row.tokens, row.usd) if row else (0, 0.0)

    def add_tokens(self, employee_id: str, tokens: int) -> int:
        self.add_usage(employee_id, None, tokens, 0.0)
        return self.tokens_today(employee_id)

    def tokens_today(self, employee_id: str) -> int:
        return self.usage_today(employee_id)[0]
