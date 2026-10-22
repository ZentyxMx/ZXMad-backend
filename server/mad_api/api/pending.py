"""Approvals, questions and client calls waiting for the employee (approvals.py)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends

from ..store import Employee
from .deps import Api
from .schemas import (
    ApproveIn,
    ClientResultIn,
    ReplyIn,
)


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc, employee = api.svc, api.employee

    @router.get("/v1/pending")
    def pending(emp: Employee = Depends(employee)) -> dict[str, Any]:
        return svc().brain.pending_of(emp)

    @router.post("/v1/questions/{qid}/reply")
    async def reply(qid: str, body: ReplyIn, emp: Employee = Depends(employee)) -> dict[str, bool]:
        return {"ok": svc().brain.answer(emp, qid, body.text.strip())}

    @router.post("/v1/client-calls/{cid}/result")
    async def client_result(cid: str, body: ClientResultIn, emp: Employee = Depends(employee)) -> dict[str, bool]:
        """MADI ran (or the employee denied) a PC action of the general chat. Once, by its owner."""
        result = json.dumps({"ok": body.ok and not body.denied, "denied": body.denied, "output": body.output})
        return {"ok": svc().brain.answer(emp, cid, result, kinds=("client",))}

    @router.post("/v1/approvals/{aid}")
    async def approve(aid: str, body: ApproveIn, emp: Employee = Depends(employee)) -> dict[str, bool]:
        # Only approvals (a question is answered with its text) and only the action the card showed.
        return {"ok": svc().brain.answer(emp, aid, body.allow, body.action_hash, ("approval",), require_hash=True)}

    return router
