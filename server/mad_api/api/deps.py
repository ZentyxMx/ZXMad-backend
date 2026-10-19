"""What every router of `/v1` shares: the services, the employee behind the Bearer token and the
mapping of the Brain's errors to HTTP."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from fastapi import HTTPException

from ..brain import GoalError
from ..readiness import ReadinessMonitor
from ..store import Employee


@dataclass(frozen=True)
class Api:
    # The running services (main.Services); set once the app has started.
    svc: Callable[[], Any]
    # FastAPI dependency: the authenticated, rate-limited employee (401/429 otherwise).
    employee: Callable[..., Employee]

    @cached_property
    def readiness(self) -> ReadinessMonitor:
        return ReadinessMonitor(self.svc)

    def kb_audit(self, emp: Employee, kind: str, detail: str) -> None:
        """Appends to the department's knowledge-base chain (`kb-<department>`)."""
        s = self.svc()
        entry = s.store.audit(
            f"kb-{emp.department_id}", emp.id, kind, None, detail, actor=emp.id, department_id=emp.department_id
        )
        s.bus.domain("mad.audit.recorded", entry)


def guarded[T](f: Callable[[], T]) -> T:
    """Runs a Brain command; a goal that is not the caller's is 404, a wrong state 409."""
    try:
        return f()
    except GoalError as e:
        raise HTTPException(404 if "not found" in str(e) else 409, str(e)) from e
