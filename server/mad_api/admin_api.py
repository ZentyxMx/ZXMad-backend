"""Department administration over HTTP (phase 11.8). Only admins, and only over their own
department: policy, employees (create, rotate, revoke, activate, role), today's usage and the
department's audit chains. Every change is appended to the `admin-<department>` audit chain.
Admins cannot revoke themselves or change their own role (no lock-out by mistake).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, ValidationError

from .governance import DepartmentPolicy
from .models import Camel
from .store import Employee


class NewEmployeeIn(Camel):
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(default="", max_length=320)
    role: Literal["member", "admin"] = "member"


class RoleIn(Camel):
    role: Literal["member", "admin"]


def build_router(svc: Callable[[], Any], employee: Callable[..., Employee]) -> APIRouter:
    router = APIRouter(prefix="/v1/admin")

    def admin(emp: Employee = Depends(employee)) -> Employee:
        if emp.role != "admin":
            raise HTTPException(403, "department admins only")
        return emp

    def log(emp: Employee, detail: str) -> None:
        s = svc()
        entry = s.store.audit(
            f"admin-{emp.department_id}", emp.id, "admin", None, detail, actor=emp.id, department_id=emp.department_id
        )
        s.bus.domain("mad.audit.recorded", entry)

    def member_of(emp: Employee, employee_id: str, allow_self: bool = False) -> Employee:
        target = svc().store.employee(employee_id)
        if target is None or target.department_id != emp.department_id:
            raise HTTPException(404, "employee not found")
        if target.id == emp.id and not allow_self:
            raise HTTPException(409, "you cannot do that to yourself")
        return target

    @router.get("/policy")
    async def get_policy(emp: Employee = Depends(admin)) -> dict[str, Any]:
        return svc().brain.policy(emp.department_id).dump()

    @router.put("/policy")
    async def put_policy(body: dict[str, Any], emp: Employee = Depends(admin)) -> dict[str, Any]:
        try:
            policy = DepartmentPolicy.model_validate(body)
        except ValidationError as e:
            raise HTTPException(422, e.errors(include_url=False, include_context=False)) from e
        data = policy.dump()
        svc().store.set_department_policy(emp.department_id, data, emp.id)
        log(emp, f"policy {data}")
        return data

    @router.get("/employees")
    async def employees(emp: Employee = Depends(admin)) -> list[dict[str, Any]]:
        store = svc().store
        out = []
        for e in store.employees(emp.department_id):
            tokens, usd = store.usage_today(e.id)
            out.append(
                {
                    "id": e.id,
                    "name": e.name,
                    "email": e.email,
                    "role": e.role,
                    "active": e.active,
                    "tokenExpiresAt": e.expires_at,
                    "lastUsedAt": e.last_used_at,
                    "todayTokens": tokens,
                    "todayUsd": usd,
                }
            )
        return out

    @router.post("/employees")
    async def create(body: NewEmployeeIn, emp: Employee = Depends(admin)) -> dict[str, Any]:
        s = svc()
        new, token = s.store.create_employee(
            emp.department_id, body.name, body.email, body.role, s.settings.token_ttl_days
        )
        log(emp, f"created employee {new.id} role={body.role}")
        return {"id": new.id, "token": token, "tokenExpiresAt": new.expires_at}

    @router.post("/employees/{employee_id}/rotate")
    async def rotate(employee_id: str, emp: Employee = Depends(admin)) -> dict[str, Any]:
        target = member_of(emp, employee_id, allow_self=True)
        token = svc().store.rotate_token(target.id, svc().settings.token_ttl_days)
        log(emp, f"rotated the token of {target.id}")
        return {"id": target.id, "token": token}

    @router.post("/employees/{employee_id}/revoke")
    async def revoke(employee_id: str, emp: Employee = Depends(admin)) -> dict[str, bool]:
        target = member_of(emp, employee_id)
        svc().store.set_active(target.id, False)
        log(emp, f"revoked {target.id}")
        return {"ok": True}

    @router.post("/employees/{employee_id}/activate")
    async def activate(employee_id: str, emp: Employee = Depends(admin)) -> dict[str, bool]:
        target = member_of(emp, employee_id)
        svc().store.set_active(target.id, True)
        log(emp, f"activated {target.id}")
        return {"ok": True}

    @router.put("/employees/{employee_id}/role")
    async def role(employee_id: str, body: RoleIn, emp: Employee = Depends(admin)) -> dict[str, str]:
        target = member_of(emp, employee_id)
        svc().store.set_role(target.id, body.role)
        log(emp, f"role of {target.id} = {body.role}")
        return {"role": body.role}

    @router.get("/usage")
    async def usage(emp: Employee = Depends(admin)) -> dict[str, Any]:
        s = svc()
        tokens, usd = s.store.department_usage_today(emp.department_id)
        policy = s.brain.policy(emp.department_id)
        return {
            "todayTokens": tokens,
            "todayUsd": usd,
            "dailyTokenBudget": policy.daily_token_budget or s.settings.department_daily_token_budget or None,
            "dailyUsdBudget": policy.daily_usd_budget or s.settings.department_daily_usd_budget or None,
        }

    @router.get("/audit")
    async def audit(scope: Literal["admin", "kb"] = "admin", emp: Employee = Depends(admin)) -> list[dict[str, Any]]:
        return svc().store.audit_of(f"{scope}-{emp.department_id}")

    return router
