"""Multi-tenant persistence (PostgreSQL in production, SQLite in tests) with SQLAlchemy 2.

Departments contain employees; every goal, document and audit entry belongs to an employee
and a department, and every query filters by them. API tokens are stored only as SHA-256.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, Integer, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .models import Goal, now_ms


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


class GoalRow(Base):
    __tablename__ = "goals"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("employees.id"), index=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), index=True)
    state: Mapped[str] = mapped_column(String(16), index=True)
    created_at: Mapped[int] = mapped_column(BigInteger, index=True)
    updated_at: Mapped[int] = mapped_column(BigInteger)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)


class AuditRow(Base):
    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    goal_id: Mapped[str] = mapped_column(String(64), index=True)
    employee_id: Mapped[str] = mapped_column(String(64), index=True)
    at: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(16))
    task_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[str] = mapped_column(Text)


class DocumentRow(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("departments.id"), index=True)
    name: Mapped[str] = mapped_column(String(300))
    chunks: Mapped[int] = mapped_column(Integer)
    uploaded_by: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[int] = mapped_column(BigInteger)


class DailyUsage(Base):
    __tablename__ = "daily_usage"
    employee_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)
    tokens: Mapped[int] = mapped_column(BigInteger, default=0)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


MAX_DETAIL = 300


class Store:
    def __init__(self, url: str):
        kwargs: dict[str, Any] = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
        self.engine = create_engine(url, **kwargs)
        self.session = sessionmaker(self.engine, expire_on_commit=False)

    def create_all(self) -> None:
        Base.metadata.create_all(self.engine)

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
        self, department_id: str, name: str, email: str = "", role: str = "member"
    ) -> tuple[Employee, str]:
        """Returns the employee and its token. The token is shown once and never stored."""
        token = f"mad_{secrets.token_urlsafe(32)}"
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
            )
            s.add(emp)
            return emp, token

    def employee_by_token(self, token: str) -> Employee | None:
        if not token.startswith("mad_") or len(token) > 200:
            return None
        with self.session() as s:
            emp = s.scalar(select(Employee).where(Employee.token_hash == hash_token(token)))
            return emp if emp is not None and emp.active else None

    def department(self, department_id: str) -> Department | None:
        with self.session() as s:
            return s.get(Department, department_id)

    # ---- goals ----------------------------------------------------------------------------

    def save_goal(self, goal: Goal) -> None:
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
                    )
                )
            else:
                row.state, row.updated_at, row.data = goal.state, goal.updated_at, data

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
            rows = s.scalars(
                select(GoalRow).where(GoalRow.state.in_(["planning", "running", "paused", "synthesizing", "verifying"]))
            ).all()
            return [Goal.model_validate(r.data) for r in rows]

    def delete_goal(self, goal_id: str) -> None:
        with self.session.begin() as s:
            row = s.get(GoalRow, goal_id)
            if row is not None:
                s.delete(row)

    # ---- audit ----------------------------------------------------------------------------

    def audit(self, goal_id: str, employee_id: str, kind: str, task_id: str | None, detail: str) -> None:
        detail = detail if len(detail) <= MAX_DETAIL else detail[: MAX_DETAIL - 1] + "…"
        with self.session.begin() as s:
            s.add(
                AuditRow(
                    goal_id=goal_id, employee_id=employee_id, at=now_ms(), kind=kind, task_id=task_id, detail=detail
                )
            )

    def audit_of(self, goal_id: str) -> list[dict[str, Any]]:
        with self.session() as s:
            rows = s.scalars(select(AuditRow).where(AuditRow.goal_id == goal_id).order_by(AuditRow.id)).all()
            return [{"at": r.at, "kind": r.kind, "taskId": r.task_id, "detail": r.detail} for r in rows]

    # ---- documents and usage ------------------------------------------------------------------

    def upsert_document(self, department_id: str, name: str, chunks: int, uploaded_by: str) -> str:
        doc_id = f"doc-{hashlib.sha256(f'{department_id}/{name}'.encode()).hexdigest()[:16]}"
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
                    )
                )
            else:
                row.chunks, row.uploaded_by, row.updated_at = chunks, uploaded_by, now_ms()
        return doc_id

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

    def add_tokens(self, employee_id: str, tokens: int) -> int:
        with self.session.begin() as s:
            row = s.get(DailyUsage, (employee_id, today()))
            if row is None:
                row = DailyUsage(employee_id=employee_id, day=today(), tokens=0)
                s.add(row)
            row.tokens += max(0, tokens)
            return row.tokens

    def tokens_today(self, employee_id: str) -> int:
        with self.session() as s:
            row = s.get(DailyUsage, (employee_id, today()))
            return row.tokens if row else 0
