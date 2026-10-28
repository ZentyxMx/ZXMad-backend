"""Goals: submit, list, read, execute, cancel, delete, retry, audit and artifacts."""

from __future__ import annotations

import asyncio
import io
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response

from .. import audit as chain
from ..brain import GoalError
from ..execution_evidence import EvidencePage, evidence_context, task_evidence
from ..learning import learning_report
from ..models import LogLine
from ..project_architect import project_report
from ..store import Employee
from .deps import Api, guarded
from .schemas import (
    SubmitIn,
)


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc, employee = api.svc, api.employee

    @router.post("/v1/goals")
    async def submit(
        body: SubmitIn,
        emp: Employee = Depends(employee),
        idempotency_key: str | None = Header(default=None, max_length=100),
    ) -> dict[str, str]:
        try:
            gid = await svc().brain.submit(
                emp,
                body.text,
                body.attachments,
                body.autonomy,
                body.locale or "",
                idempotency_key or None,
                body.repo,
                follow_up=body.follow_up,
                mode=body.mode,
                local_project=body.local_project,
                chat_model=body.chat_model,
                client_tools=[t.model_dump() for t in body.client_tools],
                team=body.team,
                team_mode=body.team_mode,
                workflow=body.workflow,
            )
        except GoalError as e:
            raise HTTPException(422, str(e)) from e
        return {"id": gid}

    @router.get("/v1/goals")
    async def goals(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return svc().brain.goals(emp)

    @router.get("/v1/goals/{goal_id}")
    async def goal(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        g = guarded(lambda: svc().brain.goal(emp, goal_id))
        data = g.dump()
        for k in ("ownerId", "departmentId", "tokenBudget"):
            data.pop(k, None)
        return data

    @router.get("/v1/goals/{goal_id}/execution-evidence", response_model=EvidencePage)
    async def execution_evidence(
        goal_id: str,
        response: Response,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=100),
        snapshot: str | None = Query(None, pattern=r"^[a-f0-9]{64}$"),
        emp: Employee = Depends(employee),
    ) -> EvidencePage:
        g = guarded(lambda: svc().brain.goal(emp, goal_id))
        approvals = svc().store.approvals_of_goal(g.id, emp.id)
        clients = svc().store.client_calls_of(g.id, emp.id, limit=129)
        context = evidence_context(g, approvals, clients)
        if snapshot is not None and snapshot != context["snapshot_sha256"]:
            raise HTTPException(409, "execution evidence changed; restart from offset 0")
        if offset > len(g.tasks):
            raise HTTPException(422, "offset exceeds task count")
        response.headers["Cache-Control"] = "no-store"
        end = offset + limit
        return EvidencePage(
            goal_id=g.id,
            total=len(g.tasks),
            offset=offset,
            next_offset=end if end < len(g.tasks) else None,
            approvals_truncated=len(approvals) > 500,
            learning=learning_report(g),
            workflow=g.workflow,
            project=project_report(g),
            items=[task_evidence(g, t, approvals[:500]) for t in g.tasks[offset:end]],
            **context,
        )

    @router.get("/v1/goals/{goal_id}/tasks/{task_id}/logs", response_model=list[LogLine])
    async def task_logs(goal_id: str, task_id: str, emp: Employee = Depends(employee)) -> list[LogLine]:
        g = guarded(lambda: svc().brain.goal(emp, goal_id))
        task = g.task(task_id)
        if task is None:
            raise HTTPException(404, "task not found")
        return task.log

    @router.get("/v1/goals/{goal_id}/agent-instances")
    async def agent_instances(goal_id: str, emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        g = guarded(lambda: svc().brain.goal(emp, goal_id))
        return [
            {
                "instanceId": f"{g.id}:{t.id}",
                "goalId": g.id,
                "taskId": t.id,
                "templateId": t.template_id,
                "templateVersion": t.template_version,
                "skills": [s.dump() for s in t.skills],
                "repositoryParentTaskId": t.repository_parent_task_id,
                "repositoryParentTaskIds": t.repository_parent_task_ids,
                "repositoryBaseCommit": t.repository_base_commit,
                "repositoryMergeParents": t.repository_merge_parents,
                "repositoryResultCommit": t.repository_result_commit,
                "expiresAt": t.expires_at,
                "tokenBudget": t.token_budget,
                "budgetUsd": t.budget_usd,
                "usage": t.usage.dump(),
                "agent": t.agent,
                "state": t.state,
                "dependsOn": t.depends_on,
                "attempts": t.attempts,
                "error": t.error,
                "tests": t.tests,
                "diff": t.diff,
                "costUsd": t.cost_usd,
            }
            for t in g.tasks
            if t.template_id
        ]

    @router.post("/v1/goals/{goal_id}/execute")
    async def execute(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.execute(emp, goal_id))
        return {"ok": True}

    @router.post("/v1/goals/{goal_id}/cancel")
    async def cancel(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.cancel_goal(emp, goal_id))
        return {"ok": True}

    @router.post("/v1/goals/{goal_id}/pause")
    async def pause(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        """No new task or chat round starts; what runs now finishes. The goal then shows `paused` with
        `pauseReason: "employee"`, also after a restart, until resumed or cancelled."""
        guarded(lambda: svc().brain.pause_goal(emp, goal_id))
        return {"ok": True}

    @router.post("/v1/goals/{goal_id}/resume")
    async def resume(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.resume_goal(emp, goal_id))
        return {"ok": True}

    @router.delete("/v1/goals/{goal_id}")
    async def delete(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.delete_goal(emp, goal_id))
        return {"ok": True}

    @router.post("/v1/goals/{goal_id}/tasks/{task_id}/cancel")
    async def cancel_task(goal_id: str, task_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.cancel_task(emp, goal_id, task_id))
        return {"ok": True}

    @router.post("/v1/goals/{goal_id}/tasks/{task_id}/retry")
    async def retry_task(goal_id: str, task_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.retry_task(emp, goal_id, task_id))
        return {"ok": True}

    def owned_scope(emp: Employee, goal_id: str) -> None:
        """A goal's audit is readable by its owner, also after the goal was deleted."""
        try:
            svc().brain.goal(emp, goal_id)
        except GoalError:
            entries = svc().store.audit_of(goal_id)
            if not entries or entries[0]["employeeId"] != emp.id:
                raise HTTPException(404, "goal not found") from None

    @router.get("/v1/goals/{goal_id}/audit")
    def audit(goal_id: str, emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        owned_scope(emp, goal_id)
        return svc().store.audit_of(goal_id)

    @router.get("/v1/goals/{goal_id}/audit/verify")
    def audit_verify(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        owned_scope(emp, goal_id)
        return chain.verify(svc().store.audit_of(goal_id))

    @router.get("/v1/goals/{goal_id}/artifacts/{artifact_id}")
    async def artifact(goal_id: str, artifact_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        goal = guarded(lambda: svc().brain.goal(emp, goal_id))
        art = next((a for a in goal.artifacts if a.id == artifact_id), None)
        if art is not None and art.kind in ("image", "video"):
            return {
                "text": "",
                "mimeType": art.mime_type,
                "size": art.size,
                "contentUrl": f"/v1/goals/{goal_id}/artifacts/{artifact_id}/content",
            }
        return {"text": guarded(lambda: svc().brain.artifact_text(emp, goal_id, artifact_id))}

    @router.get("/v1/goals/{goal_id}/artifacts/{artifact_id}/content")
    async def artifact_content(goal_id: str, artifact_id: str, emp: Employee = Depends(employee)) -> Response:
        data, mime = guarded(lambda: svc().brain.artifact_bytes(emp, goal_id, artifact_id))
        return Response(
            data,
            media_type=mime,
            headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff", "Cache-Control": "private"},
        )

    @router.get("/v1/goals/{goal_id}/artifacts/{artifact_id}/thumbnail")
    async def artifact_thumbnail(
        goal_id: str, artifact_id: str, size: int = Query(256, ge=32, le=512), emp: Employee = Depends(employee)
    ) -> Response:
        """A small JPEG of an image artifact for galleries (the full file stays at /content)."""
        data, mime = guarded(lambda: svc().brain.artifact_bytes(emp, goal_id, artifact_id))
        if not mime.startswith("image/"):
            raise HTTPException(409, "only image artifacts have thumbnails")
        try:
            thumb = await asyncio.to_thread(thumbnail, data, size)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return Response(
            thumb,
            media_type="image/jpeg",
            headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff", "Cache-Control": "private"},
        )

    @router.get("/v1/media")
    def media_gallery(
        response: Response,
        offset: int = Query(0, ge=0),
        limit: int | None = Query(None, ge=1, le=200),
        emp: Employee = Depends(employee),
    ) -> list[dict[str, Any]]:
        """The employee's images and videos across their goals (newest first). With `limit`, one page;
        `X-Total-Count` always tells how many there are."""
        items = svc().brain.media_of(emp)
        response.headers["X-Total-Count"] = str(len(items))
        return items[offset : offset + limit] if limit is not None else items[offset:]

    return router


MAX_THUMBNAIL_SOURCE_PIXELS = 50_000_000


def thumbnail(data: bytes, size: int) -> bytes:
    """A JPEG no larger than `size` on its longest side; huge or broken images are refused."""
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > MAX_THUMBNAIL_SOURCE_PIXELS:
                raise ValueError("the image is too large for a thumbnail")
            im.thumbnail((size, size))
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "JPEG", quality=80, optimize=True)
            return buf.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise ValueError("the image could not be read") from e
