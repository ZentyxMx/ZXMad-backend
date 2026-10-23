"""The employee: profile, preferences, memory and scoped MCP tokens."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from ..brain import GoalError
from ..mcp_server import ALL_SCOPES, SCOPES
from ..store import Employee
from .deps import Api
from .schemas import (
    PreferencesIn,
    RememberIn,
    TokenIn,
)


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc, employee = api.svc, api.employee

    @router.get("/v1/me")
    async def me(emp: Employee = Depends(employee)) -> dict[str, Any]:
        dept = svc().store.department(emp.department_id)
        return {
            "id": emp.id,
            "name": emp.name,
            "role": emp.role,
            "department": dept.name if dept else "",
            "tokenExpiresAt": emp.expires_at,
        }

    @router.get("/v1/me/preferences")
    def get_preferences(emp: Employee = Depends(employee)) -> dict[str, Any]:
        return svc().store.preferences(emp.id)

    @router.put("/v1/me/preferences")
    async def put_preferences(body: PreferencesIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        return svc().store.set_preferences(emp.id, body.dump())

    @router.get("/v1/memory")
    def memory_list(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """Your remembered answers and your department's shared decisions."""
        return [
            {
                "id": m.id,
                "goalId": m.goal_id,
                "title": m.title,
                "scope": m.scope,
                "mine": m.employee_id == emp.id,
                "chunks": m.chunks,
                "createdAt": m.created_at,
                "kind": m.provenance.get("kind", "legacy"),
                "revoked": bool(m.provenance.get("revoked")),
                "project": m.provenance.get("project"),
                "expiresAt": m.provenance.get("expiresAt"),
            }
            for m in svc().store.memories_of(emp.id, emp.department_id)
        ]

    @router.post("/v1/goals/{goal_id}/remember")
    async def remember(goal_id: str, body: RememberIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        try:
            return await svc().brain.remember(emp, goal_id, body.scope)
        except GoalError as e:
            code = 404 if "not found" in str(e) else 403 if "admins" in str(e) else 409
            raise HTTPException(code, str(e)) from e

    @router.delete("/v1/memory/{memory_id}")
    async def forget(memory_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        try:
            await svc().brain.forget(emp, memory_id)
        except GoalError as e:
            raise HTTPException(404, str(e)) from e
        return {"ok": True}

    @router.get("/v1/tokens")
    def tokens(emp: Employee = Depends(employee)) -> dict[str, Any]:
        """Your scoped tokens for MAD's MCP server (never the token itself) and the available scopes."""
        return {
            "scopes": SCOPES,
            "tokens": [
                {
                    "id": t.id,
                    "name": t.name,
                    "scopes": t.scopes,
                    "createdAt": t.created_at,
                    "expiresAt": t.expires_at,
                    "lastUsedAt": t.last_used_at,
                    "revoked": t.revoked,
                }
                for t in svc().store.api_tokens_of(emp.id)
            ],
        }

    @router.post("/v1/tokens")
    async def create_token(body: TokenIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        """A scoped `mcp_` token for MCP clients (Claude Code, other agents). Shown once."""
        unknown = sorted(set(body.scopes) - set(ALL_SCOPES))
        if unknown:
            raise HTTPException(422, f"unknown scopes: {', '.join(unknown)}")
        row, token = svc().store.create_api_token(emp.id, body.name, body.scopes, body.ttl_days)
        entry = svc().store.audit(
            f"emp-{emp.id}",
            emp.id,
            "token",
            None,
            f"mcp token {row.id} {row.scopes}",
            actor=emp.id,
            department_id=emp.department_id,
        )
        svc().bus.domain("mad.audit.recorded", entry)
        return {"id": row.id, "token": token, "scopes": row.scopes, "expiresAt": row.expires_at}

    @router.delete("/v1/tokens/{token_id}")
    async def revoke_token(token_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        if not svc().store.revoke_api_token(emp.id, token_id):
            raise HTTPException(404, "token not found")
        svc().store.audit(f"emp-{emp.id}", emp.id, "token", None, f"revoked {token_id}", actor=emp.id)
        return {"ok": True}

    return router
