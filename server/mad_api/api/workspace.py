"""The employee's own workspace in MAD 3.0 (Bloque D): notes, tasks, generated documents and
automations. Everything belongs to the caller (employee and department from the token); anything
else is 404. The same rows are what the Brain's tools read and write.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select

from ..automations import AutomationError, AutomationIn, AutomationPatch
from ..document_engine import DocumentError, DocumentSpec
from ..models import now_ms
from ..store import Employee, NoteRow, TodoRow
from .deps import Api


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=50_000)
    tags: list[str] = Field(default_factory=list, max_length=10)


class NotePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    body: str | None = Field(default=None, min_length=1, max_length=50_000)
    tags: list[str] | None = Field(default=None, max_length=10)


class TaskIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=300)
    detail: str = Field(default="", max_length=4_000)
    due: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    priority: Literal["low", "normal", "high"] = "normal"


class TaskPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str | None = Field(default=None, min_length=1, max_length=300)
    detail: str | None = Field(default=None, max_length=4_000)
    due: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    priority: Literal["low", "normal", "high"] | None = None
    status: Literal["open", "done"] | None = None


def note_view(row: NoteRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "body": row.body,
        "original": row.original,
        "edited": row.original is not None and row.original != row.body,
        "tags": row.tags,
        "origin": row.origin,
        "goalId": row.goal_id,
        "createdAt": row.created_at,
        "updatedAt": row.updated_at,
    }


def task_view(row: TodoRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "detail": row.detail,
        "due": row.due,
        "priority": row.priority,
        "status": row.status,
        "origin": row.origin,
        "goalId": row.goal_id,
        "createdAt": row.created_at,
        "updatedAt": row.updated_at,
    }


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc, employee = api.svc, api.employee

    def own(s: Any, cls: Any, row_id: str, emp: Employee) -> Any:
        row = s.get(cls, row_id)
        if row is None or row.owner_id != emp.id or row.department_id != emp.department_id:
            raise HTTPException(404, "not found")
        return row

    # ---- notes --------------------------------------------------------------------------------

    @router.get("/v1/notes")
    def notes(
        q: str = Query("", max_length=200), limit: int = Query(50, ge=1, le=200), emp: Employee = Depends(employee)
    ):
        query = select(NoteRow).where(NoteRow.owner_id == emp.id, NoteRow.department_id == emp.department_id)
        for word in q.split()[:6]:
            like = f"%{word[:40]}%"
            query = query.where(or_(NoteRow.title.ilike(like), NoteRow.body.ilike(like)))
        with svc().store.session() as s:
            return [note_view(r) for r in s.scalars(query.order_by(NoteRow.updated_at.desc()).limit(limit))]

    @router.post("/v1/notes", status_code=201)
    def create_note(body: NoteIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        now = now_ms()
        row = NoteRow(
            id=f"nt-{uuid.uuid4().hex[:16]}",
            owner_id=emp.id,
            department_id=emp.department_id,
            title=body.title,
            body=body.body,
            original=body.body,
            tags=[t[:40] for t in body.tags],
            origin="user",
            goal_id=None,
            created_at=now,
            updated_at=now,
        )
        with svc().store.session.begin() as s:
            s.add(row)
        return note_view(row)

    @router.patch("/v1/notes/{note_id}")
    def edit_note(note_id: str, body: NotePatch, emp: Employee = Depends(employee)) -> dict[str, Any]:
        with svc().store.session.begin() as s:
            row = own(s, NoteRow, note_id, emp)
            if row.original is None:
                row.original = row.body  # the first edit keeps what was there
            for key, value in body.model_dump(exclude_none=True).items():
                setattr(row, key, value)
            row.updated_at = now_ms()
            return note_view(row)

    @router.delete("/v1/notes/{note_id}", status_code=204)
    def delete_note(note_id: str, emp: Employee = Depends(employee)) -> Response:
        with svc().store.session.begin() as s:
            s.delete(own(s, NoteRow, note_id, emp))
        return Response(status_code=204)

    # ---- tasks --------------------------------------------------------------------------------

    @router.get("/v1/tasks")
    def tasks(status: Literal["open", "done", "all"] = "open", emp: Employee = Depends(employee)):
        query = select(TodoRow).where(TodoRow.owner_id == emp.id, TodoRow.department_id == emp.department_id)
        if status != "all":
            query = query.where(TodoRow.status == status)
        with svc().store.session() as s:
            rows = s.scalars(query.order_by(TodoRow.due.is_(None), TodoRow.due, TodoRow.created_at).limit(500))
            return [task_view(r) for r in rows]

    @router.post("/v1/tasks", status_code=201)
    def create_task(body: TaskIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        now = now_ms()
        row = TodoRow(
            id=f"td-{uuid.uuid4().hex[:16]}",
            owner_id=emp.id,
            department_id=emp.department_id,
            title=body.title,
            detail=body.detail,
            due=body.due,
            priority=body.priority,
            status="open",
            origin="user",
            goal_id=None,
            created_at=now,
            updated_at=now,
        )
        with svc().store.session.begin() as s:
            s.add(row)
        return task_view(row)

    @router.patch("/v1/tasks/{task_id}")
    def edit_task(task_id: str, body: TaskPatch, emp: Employee = Depends(employee)) -> dict[str, Any]:
        with svc().store.session.begin() as s:
            row = own(s, TodoRow, task_id, emp)
            for key, value in body.model_dump(exclude_none=True).items():
                setattr(row, key, value)
            row.updated_at = now_ms()
            return task_view(row)

    @router.delete("/v1/tasks/{task_id}", status_code=204)
    def delete_task(task_id: str, emp: Employee = Depends(employee)) -> Response:
        with svc().store.session.begin() as s:
            s.delete(own(s, TodoRow, task_id, emp))
        return Response(status_code=204)

    # ---- generated documents ------------------------------------------------------------------

    def documents():
        engine = svc().documents
        if engine is None:
            raise HTTPException(503, "the document engine is not available")
        return engine

    @router.post("/v1/documents/generate", status_code=201)
    def generate(spec: DocumentSpec, emp: Employee = Depends(employee)) -> dict[str, Any]:
        try:
            return documents().generate(emp.id, emp.department_id, spec)
        except DocumentError as e:
            raise HTTPException(404 if "not found" in str(e) else 422, str(e)) from e

    @router.get("/v1/documents")
    def list_documents(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return documents().list(emp.id, emp.department_id)

    @router.get("/v1/documents/{doc_id}")
    def document(doc_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        try:
            return documents().get(emp.id, emp.department_id, doc_id)
        except DocumentError as e:
            raise HTTPException(404, str(e)) from e

    @router.get("/v1/documents/{doc_id}/versions/{version}/content")
    def document_content(doc_id: str, version: int, emp: Employee = Depends(employee)) -> Response:
        try:
            data, media, name = documents().content(emp.id, emp.department_id, doc_id, version)
        except DocumentError as e:
            raise HTTPException(409 if "changed" in str(e) else 404, str(e)) from e
        return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # ---- automations --------------------------------------------------------------------------

    def automations():
        engine = svc().automations
        if engine is None:
            raise HTTPException(503, "the automation engine is not available")
        return engine

    def guard_auto(f):
        try:
            return f()
        except AutomationError as e:
            raise HTTPException(404 if "not found" in str(e) else 409, str(e)) from e

    @router.get("/v1/automations")
    def list_automations(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return automations().list(emp)

    @router.post("/v1/automations", status_code=201)
    def create_automation(body: AutomationIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        view, token = automations().create(emp, body)
        # The webhook secret is shown once and stored only as a hash.
        return {**view, "webhookToken": token, "webhookUrl": f"/v1/automations/{view['id']}/webhook" if token else None}

    @router.get("/v1/automations/{automation_id}")
    def get_automation(automation_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        return guard_auto(lambda: automations().get(emp, automation_id))

    @router.patch("/v1/automations/{automation_id}")
    def edit_automation(automation_id: str, body: AutomationPatch, emp: Employee = Depends(employee)) -> dict[str, Any]:
        try:
            return guard_auto(lambda: automations().update(emp, automation_id, body))
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @router.post("/v1/automations/{automation_id}/activate")
    def activate(automation_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        return guard_auto(lambda: automations().set_status(emp, automation_id, "active"))

    @router.post("/v1/automations/{automation_id}/pause")
    def pause(automation_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        return guard_auto(lambda: automations().set_status(emp, automation_id, "paused"))

    @router.delete("/v1/automations/{automation_id}", status_code=204)
    def delete_automation(automation_id: str, emp: Employee = Depends(employee)) -> Response:
        guard_auto(lambda: automations().delete(emp, automation_id))
        return Response(status_code=204)

    @router.post("/v1/automations/{automation_id}/run", status_code=202)
    async def run_automation(automation_id: str, emp: Employee = Depends(employee)) -> dict[str, str]:
        try:
            return {"goalId": await automations().run_now(emp, automation_id)}
        except AutomationError as e:
            raise HTTPException(404 if "not found" in str(e) else 409, str(e)) from e

    @router.get("/v1/automations/{automation_id}/runs")
    def automation_runs(automation_id: str, emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return guard_auto(lambda: automations().history(emp, automation_id))

    @router.post("/v1/automations/{automation_id}/webhook", status_code=202)
    async def webhook(
        automation_id: str, x_mad_webhook_token: str = Header(default="", max_length=200)
    ) -> dict[str, str]:
        """No employee token: the automation's own secret (header `X-MAD-Webhook-Token`). The run is the
        owner's goal, with the owner's permissions; a wrong token looks like a missing automation."""
        try:
            return {"goalId": await automations().trigger(automation_id, x_mad_webhook_token)}
        except AutomationError as e:
            raise HTTPException(404, "not found") from e

    return router
