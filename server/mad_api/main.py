"""MAD API (FastAPI). Employees authenticate with `Authorization: Bearer mad_â€¦`; every route
works only on the caller's goals and department. Events stream as SSE with the same JSON as
the desktop's `madi:mad` channel."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import Field
from qdrant_client import AsyncQdrantClient

from .agents import AgentRunner, CrewAIRunner
from .brain import Brain, EventBus, GoalError
from .config import Settings, get_settings
from .guard import SafetyGuard
from .llm import OpenAICompat
from .models import Attachment, Camel
from .rag import KnowledgeBase
from .router import Router
from .store import Employee, Store

log = logging.getLogger("mad")
MAX_DOC_CHARS = 1_000_000


@dataclass
class Services:
    settings: Settings
    store: Store
    kb: KnowledgeBase
    llm: OpenAICompat
    router: Router
    brain: Brain


class SubmitIn(Camel):
    text: str
    attachments: list[Attachment] = Field(default_factory=list, max_length=5)
    autonomy: str | None = None
    locale: str = "es"


class ReplyIn(Camel):
    text: str = Field(max_length=4_000)


class ApproveIn(Camel):
    allow: bool


class DocumentIn(Camel):
    name: str = Field(min_length=1, max_length=300)
    text: str


class SearchIn(Camel):
    query: str = Field(min_length=1, max_length=500)
    k: int = Field(8, ge=1, le=30)


def build_services(
    settings: Settings,
    artifacts_dir: Path,
    *,
    http: httpx.AsyncClient | None = None,
    qdrant: AsyncQdrantClient | None = None,
    runner: AgentRunner | None = None,
) -> Services:
    store = Store(settings.database_url)
    llm = OpenAICompat(http or httpx.AsyncClient(), settings.vllm_key())
    router = Router(settings, llm)
    embed = None
    if settings.embed is not None:
        ep = settings.embed

        async def embed(texts: list[str], kind: str) -> list[list[float]]:
            return await llm.embed(ep, texts, kind)

    if qdrant is not None:
        client = qdrant
    elif settings.qdrant_path:
        client = AsyncQdrantClient(path=settings.qdrant_path)
    else:
        client = AsyncQdrantClient(
            url=settings.qdrant_url,
            api_key=settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key else None,
        )
    kb = KnowledgeBase(client, settings.qdrant_collection, embed=embed)
    guard = SafetyGuard(llm, settings.guard, settings.guard_required)
    brain = Brain(
        settings, store, kb, llm, router, guard, runner or CrewAIRunner(settings.vllm_key()), EventBus(), artifacts_dir
    )
    return Services(settings, store, kb, llm, router, brain)


def create_app(services: Services | None = None) -> FastAPI:
    holder: dict[str, Services] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if services is None:
            settings = get_settings()
            svc = build_services(settings, Path(settings.artifacts_dir))
        else:
            svc = services
        svc.store.create_all()
        if svc.settings.embed is not None and svc.kb.dims is None:
            try:
                svc.kb.dims = len((await svc.llm.embed(svc.settings.embed, ["dimension probe"], "query"))[0])
            except Exception:
                log.warning("embedding model unavailable; knowledge base is lexical only")
                svc.kb.embed = None
        svc.brain.start()
        holder["svc"] = svc
        yield

    app = FastAPI(title="MAD API", version="0.1.0", lifespan=lifespan)
    cors = (services.settings if services else get_settings()).cors_origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    def svc() -> Services:
        return holder["svc"]

    def employee(authorization: str = Header(default="")) -> Employee:
        token = authorization.removeprefix("Bearer ").strip()
        emp = svc().store.employee_by_token(token) if token else None
        if emp is None:
            raise HTTPException(401, "invalid or missing token")
        return emp

    def guarded(f: Any) -> Any:
        try:
            return f()
        except GoalError as e:
            raise HTTPException(404 if "not found" in str(e) else 409, str(e)) from e

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v1/info")
    async def info() -> dict[str, Any]:
        """Public: lets clients (MADI) check compatibility before asking for a token."""
        router = svc().router
        return {
            "name": "mad-api",
            "version": app.version,
            "api": 1,
            "guard": svc().settings.guard_required,
            "semantic": svc().kb.semantic,
            "roles": [r for r in ("plan", "work", "code", "vision") if router.chain(r)],
        }

    @app.get("/v1/me")
    async def me(emp: Employee = Depends(employee)) -> dict[str, Any]:
        dept = svc().store.department(emp.department_id)
        return {"id": emp.id, "name": emp.name, "role": emp.role, "department": dept.name if dept else ""}

    @app.get("/v1/router")
    async def router_status(_: Employee = Depends(employee)) -> dict[str, Any]:
        return await svc().router.status()

    @app.get("/v1/agents")
    async def agents(_: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return svc().brain.agents()

    @app.post("/v1/goals")
    async def submit(body: SubmitIn, emp: Employee = Depends(employee)) -> dict[str, str]:
        try:
            gid = await svc().brain.submit(emp, body.text, body.attachments, body.autonomy, body.locale)
        except GoalError as e:
            raise HTTPException(422, str(e)) from e
        return {"id": gid}

    @app.get("/v1/goals")
    async def goals(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return svc().brain.goals(emp)

    @app.get("/v1/goals/{goal_id}")
    async def goal(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        g = guarded(lambda: svc().brain.goal(emp, goal_id))
        data = g.dump()
        for k in ("ownerId", "departmentId", "tokenBudget"):
            data.pop(k, None)
        return data

    @app.post("/v1/goals/{goal_id}/execute")
    async def execute(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.execute(emp, goal_id))
        return {"ok": True}

    @app.post("/v1/goals/{goal_id}/cancel")
    async def cancel(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.cancel_goal(emp, goal_id))
        return {"ok": True}

    @app.delete("/v1/goals/{goal_id}")
    async def delete(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.delete_goal(emp, goal_id))
        return {"ok": True}

    @app.post("/v1/goals/{goal_id}/tasks/{task_id}/cancel")
    async def cancel_task(goal_id: str, task_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.cancel_task(emp, goal_id, task_id))
        return {"ok": True}

    @app.post("/v1/goals/{goal_id}/tasks/{task_id}/retry")
    async def retry_task(goal_id: str, task_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        guarded(lambda: svc().brain.retry_task(emp, goal_id, task_id))
        return {"ok": True}

    @app.get("/v1/goals/{goal_id}/audit")
    async def audit(goal_id: str, emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        guarded(lambda: svc().brain.goal(emp, goal_id))
        return svc().store.audit_of(goal_id)

    @app.get("/v1/goals/{goal_id}/artifacts/{artifact_id}")
    async def artifact(goal_id: str, artifact_id: str, emp: Employee = Depends(employee)) -> dict[str, str]:
        return {"text": guarded(lambda: svc().brain.artifact_text(emp, goal_id, artifact_id))}

    @app.get("/v1/pending")
    async def pending(emp: Employee = Depends(employee)) -> dict[str, Any]:
        return svc().brain.pending_of(emp)

    @app.post("/v1/questions/{qid}/reply")
    async def reply(qid: str, body: ReplyIn, emp: Employee = Depends(employee)) -> dict[str, bool]:
        return {"ok": svc().brain.answer(emp, qid, body.text.strip())}

    @app.post("/v1/approvals/{aid}")
    async def approve(aid: str, body: ApproveIn, emp: Employee = Depends(employee)) -> dict[str, bool]:
        return {"ok": svc().brain.answer(emp, aid, body.allow)}

    @app.get("/v1/kb")
    async def kb_list(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        s = svc()
        dept = s.store.department(emp.department_id)
        docs = s.store.documents_of(emp.department_id)
        return [
            {
                "id": f"dept-{emp.department_id}",
                "name": dept.name if dept else emp.department_id,
                "kind": "project",
                "root": "",
                "files": len(docs),
                "chunks": sum(d.chunks for d in docs),
                "semantic": s.kb.semantic,
                "embedModel": s.settings.embed.model if s.kb.semantic and s.settings.embed else None,
                "updatedAt": max((d.updated_at for d in docs), default=0),
                "skipped": 0,
                "truncated": False,
                "progress": None,
            }
        ]

    @app.get("/v1/kb/documents")
    def kb_documents(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return [
            {"id": d.id, "name": d.name, "chunks": d.chunks, "updatedAt": d.updated_at}
            for d in svc().store.documents_of(emp.department_id)
        ]

    @app.post("/v1/kb/documents")
    async def kb_upload(body: DocumentIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        if len(body.text) > MAX_DOC_CHARS:
            raise HTTPException(413, "document too large")
        s = svc()
        doc_id = s.store.upsert_document(emp.department_id, body.name, 0, emp.id)
        n = await s.kb.ingest(emp.department_id, doc_id, body.name, body.text)
        s.store.upsert_document(emp.department_id, body.name, n, emp.id)
        return {"id": doc_id, "chunks": n}

    @app.delete("/v1/kb/documents/{doc_id}")
    async def kb_delete(doc_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        s = svc()
        if not s.store.delete_document(emp.department_id, doc_id):
            raise HTTPException(404, "document not found")
        await s.kb.delete_document(emp.department_id, doc_id)
        return {"ok": True}

    @app.post("/v1/kb/search")
    async def kb_search(body: SearchIn, emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        s = svc()
        dept = s.store.department(emp.department_id)
        hits = await s.kb.search(emp.department_id, body.query, body.k, collection_name=dept.name if dept else "")
        return [h.dump() for h in hits]

    @app.get("/v1/events")
    async def events(request: Request, goal: str | None = None, emp: Employee = Depends(employee)) -> StreamingResponse:
        """All of the employee's events; with `?goal=<id>` the stream ends when that goal ends."""
        bus = svc().brain.bus
        q = bus.subscribe(emp.id)

        async def stream() -> AsyncIterator[str]:
            try:
                yield ": connected\n\n"
                while not await request.is_disconnected():
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    if goal is not None and ev.get("type") == "done" and ev.get("goalId") == goal:
                        return
            finally:
                bus.unsubscribe(emp.id, q)

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    return app


def app() -> FastAPI:  # uvicorn --factory mad_api.main:app
    return create_app()
