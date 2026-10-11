"""MAD API (FastAPI), the entry to the Control Plane. Employees authenticate with
`Authorization: Bearer mad_…`; every route works only on the caller's goals and department.
Events stream as SSE with ids, so clients can resume with `Last-Event-ID`."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import Field
from qdrant_client import AsyncQdrantClient

from . import a2a_server, admin_api, metrics
from . import audit as chain
from .a2a_client import RemoteAgents
from .a2a_client import load as load_agents
from .agents import AgentRunner, CrewAIRunner
from .brain import Brain, GoalError
from .code.claude import HttpClaude, LocalClaude
from .code.exec import Limits
from .code.projects import ProjectError, architectures
from .code.repos import GitError
from .code.repos import load as load_repos
from .code.service import CodeService
from .config import Settings, get_settings
from .documents import DocumentError
from .documents import decode as decode_file
from .events import EventBus, build_bus
from .guard import SafetyGuard
from .llm import OpenAICompat
from .mcp_client import McpManager
from .mcp_config import load as load_mcp
from .mcp_server import ALL_SCOPES, SCOPES, Principal, auth_app, build_mcp
from .media import NvidiaMedia
from .memory import Memory
from .models import Attachment, Camel
from .policy import can_delete_document, can_write_kb
from .rag import KnowledgeBase
from .router import Router
from .seal import sealed_client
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
    guard: SafetyGuard
    bus: EventBus
    mcp: McpManager | None = None
    code: CodeService | None = None
    app_version: str = "0.2.0"
    remote: RemoteAgents | None = None
    memory: Memory | None = None


class ClientToolIn(Camel):
    name: str = Field(min_length=3, max_length=64)
    description: str = Field(default="", max_length=1_000)
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    access: Literal["read", "write"] = "write"
    critical: bool = False


class SubmitIn(Camel):
    text: str
    attachments: list[Attachment] = Field(default_factory=list, max_length=5)
    autonomy: str | None = None
    # Unset: the employee's preference, else Spanish.
    locale: str | None = None
    # Phase 11.7: the goal this one continues (its question and answer become context).
    follow_up: str | None = Field(default=None, max_length=64)
    # One of the operator's repositories (GET /v1/repos) for code tasks.
    repo: str | None = Field(default=None, max_length=40)
    # "documents" (plan of agents over the knowledge base) or "chat" (general, with PC actions).
    mode: Literal["documents", "chat"] = "documents"
    # Chat: the employee's integrations and MCP tools MADI can run for it (chat_mode.ClientTool).
    client_tools: list[ClientToolIn] = Field(default_factory=list, max_length=80)


class ClientResultIn(Camel):
    """What MADI did with a PC action: done (`ok`), failed, or denied by the employee."""

    ok: bool = False
    denied: bool = False
    output: str = Field(default="", max_length=60_000)


class ReplyIn(Camel):
    text: str = Field(max_length=4_000)


class ApproveIn(Camel):
    allow: bool
    # Optional: the hash shown on the card. When sent, the decision only applies to that action.
    action_hash: str | None = Field(default=None, max_length=64)


class ProjectIn(Camel):
    """A new project from one of MAD's architecture templates (code/projects.py)."""

    name: str = Field(min_length=2, max_length=40)
    architecture: str = Field(min_length=1, max_length=40)
    # The employee's own architecture (template ), or notes for a ready-made one.
    custom_architecture: str | None = Field(default=None, max_length=8_000)


class DocumentIn(Camel):
    name: str = Field(min_length=1, max_length=300)
    text: str = ""
    # Phase 11.4: a PDF or DOCX as base64 instead of `text` (its text is indexed).
    data: str | None = None
    mime_type: str | None = None


class PreferencesIn(Camel):
    locale: Literal["es", "en"] | None = None
    autonomy: Literal["advisor", "assistant", "autonomous"] | None = None
    style: Literal["concise", "detailed"] | None = None


class RememberIn(Camel):
    scope: Literal["me", "department"] = "me"


class TokenIn(Camel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str] = Field(min_length=1)
    ttl_days: int = Field(default=30, ge=1, le=365)


class SearchIn(Camel):
    query: str = Field(min_length=1, max_length=500)
    k: int = Field(8, ge=1, le=30)


class RateLimiter:
    """Requests per employee in a sliding minute (per process)."""

    def __init__(self, per_min: int, clock=time.monotonic):
        self.per_min = per_min
        self.clock = clock
        self.hits: dict[str, deque[float]] = {}

    def allow(self, key: str) -> bool:
        if self.per_min <= 0:
            return True
        now = self.clock()
        q = self.hits.setdefault(key, deque())
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_min:
            return False
        q.append(now)
        return True


def build_services(
    settings: Settings,
    artifacts_dir: Path,
    *,
    http: httpx.AsyncClient | None = None,
    qdrant: AsyncQdrantClient | None = None,
    runner: AgentRunner | None = None,
    bus: EventBus | None = None,
    mcp: McpManager | None = None,
    code: CodeService | None = None,
    remote: RemoteAgents | None = None,
) -> Services:
    store = Store(settings.database_url)
    llm = OpenAICompat(http or sealed_client(settings), settings.vllm_key())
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
    guard = SafetyGuard(llm, settings.guard, settings.guard_required, timeout_s=settings.guard_timeout_s)
    events = bus or build_bus(
        settings.nats_url,
        settings.nats_token.get_secret_value() if settings.nats_token else None,
        settings.nats_stream,
        settings.event_replay,
    )
    if mcp is None:
        mcp_config = load_mcp(settings.mcp_config)
        mcp = McpManager(mcp_config, Path(settings.mcp_workdir)) if mcp_config.servers else None
    if code is None:
        repos = load_repos(settings.code_repos)
        # MAD_PROJECTS_ROOT: new projects from the templates count as repositories too.
        if repos.repos or settings.projects_root:
            code = CodeService.build(
                repos,
                Path(settings.code_workdir),
                settings.runner_url,
                settings.runner_token.get_secret_value() if settings.runner_token else None,
                Limits(
                    timeout_s=settings.code_command_timeout_s,
                    cpu_s=settings.code_cpu_s,
                    memory_mb=settings.code_memory_mb,
                ),
                settings.code_max_file_bytes,
                delegate=(
                    HttpClaude(settings.claude_url, settings.claude_token.get_secret_value())
                    if settings.claude_url and settings.claude_token
                    else LocalClaude(
                        settings.claude_executable,
                        Path(settings.code_workdir),
                        settings.claude_model,
                        settings.claude_max_turns,
                        settings.claude_timeout_s,
                    )
                    if settings.claude_executable
                    else None
                ),
                projects_root=Path(settings.projects_root) if settings.projects_root else None,
            )
    memory = Memory(client, store, settings.memory_collection, embed=embed) if settings.memory_enabled else None
    if remote is None:
        agents = load_agents(settings.a2a_agents)
        remote = RemoteAgents(agents) if agents.agents else None
    media = None
    if settings.media_enabled:
        media = NvidiaMedia(
            llm.http,
            settings.media_key(),
            settings.media_url,
            settings.media_status_url,
            settings.image_model,
            settings.video_model,
            settings.media_poll_timeout_s,
        )
    brain = Brain(
        settings,
        store,
        kb,
        llm,
        router,
        guard,
        runner or CrewAIRunner(settings.vllm_key()),
        events,
        artifacts_dir,
        mcp,
        code,
        media,
        remote,
        memory,
    )
    return Services(settings, store, kb, llm, router, brain, guard, events, mcp, code, remote=remote, memory=memory)


def create_app(services: Services | None = None) -> FastAPI:
    holder: dict[str, Services] = {}
    settings0 = services.settings if services else get_settings()
    metrics.setup_logging(settings0.log_json)
    limiter = RateLimiter(settings0.rate_limit_per_min)
    mcp_holder: dict[str, Any] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        if services is None:
            settings = get_settings()
            svc = build_services(settings, Path(settings.artifacts_dir))
        else:
            svc = services
        svc.store.migrate()
        if svc.settings.embed is not None and svc.kb.dims is None:
            try:
                svc.kb.dims = len((await svc.llm.embed(svc.settings.embed, ["dimension probe"], "query"))[0])
            except Exception:
                log.warning("embedding model unavailable; knowledge base is lexical only")
                svc.kb.embed = None
        if svc.memory is not None:
            svc.memory.kb.embed, svc.memory.kb.dims = svc.kb.embed, svc.kb.dims
        await svc.bus.start()
        if svc.mcp is not None:
            await svc.mcp.start()
        if svc.remote is not None:
            await svc.remote.refresh()
        svc.brain.start()
        holder["svc"] = svc
        mcp_holder["server"] = build_mcp(svc.brain)
        mcp_holder["app"] = mcp_holder["server"].streamable_http_app()
        try:
            async with mcp_holder["server"].session_manager.run():
                yield
        finally:
            await svc.brain.stop()
            if svc.mcp is not None:
                await svc.mcp.stop()
            await svc.bus.stop()

    app = FastAPI(title="MAD API", version="0.2.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings0.cors_origins,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "Last-Event-ID"],
    )

    def svc() -> Services:
        return holder["svc"]

    def mcp_principal(token: str) -> Principal | None:
        """An `mcp_` token gives its scopes; an employee's own token gives all of them."""
        store = svc().store
        if token.startswith("mcp_"):
            found = store.api_token(token)
            if found is None:
                return None
            emp, scopes = found
            principal = Principal(emp, frozenset(scopes))
        else:
            emp = store.employee_by_token(token)
            if emp is None:
                return None
            principal = Principal(emp, frozenset(ALL_SCOPES))
        if not limiter.allow(emp.id):
            metrics.HTTP_LIMITED.inc()
            return None
        return principal

    def base_url(request: Request) -> str:
        configured = svc().settings.public_url
        return (configured or str(request.base_url)).rstrip("/")

    app.include_router(a2a_server.build_router(svc, mcp_principal, base_url))

    async def mcp_endpoint(scope: dict, receive: Any, send: Any) -> None:
        await auth_app(mcp_holder["app"], mcp_principal)(scope, receive, send)

    app.mount("/mcp", mcp_endpoint)

    def employee(authorization: str = Header(default="")) -> Employee:
        token = authorization.removeprefix("Bearer ").strip()
        emp = svc().store.employee_by_token(token) if token else None
        if emp is None:
            raise HTTPException(401, "invalid, expired or missing token")
        if not limiter.allow(emp.id):
            metrics.HTTP_LIMITED.inc()
            raise HTTPException(429, "too many requests; try again in a minute")
        return emp

    app.include_router(admin_api.build_router(svc, employee))

    def guarded(f: Any) -> Any:
        try:
            return f()
        except GoalError as e:
            raise HTTPException(404 if "not found" in str(e) else 409, str(e)) from e

    def kb_audit(emp: Employee, kind: str, detail: str) -> None:
        entry = svc().store.audit(
            f"kb-{emp.department_id}", emp.id, kind, None, detail, actor=emp.id, department_id=emp.department_id
        )
        svc().bus.domain("mad.audit.recorded", entry)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/metrics")
    async def metrics_route(authorization: str = Header(default="")) -> Response:
        expected = svc().settings.metrics_token
        if expected is None:
            raise HTTPException(404, "metrics are disabled (set MAD_METRICS_TOKEN)")
        if authorization.removeprefix("Bearer ").strip() != expected.get_secret_value():
            raise HTTPException(401, "invalid metrics token")
        return Response(metrics.render(), media_type="text/plain; version=0.0.4")

    @app.get("/v1/info")
    async def info() -> dict[str, Any]:
        """Public: lets clients (MADI) check compatibility before asking for a token."""
        s = svc()
        return {
            "name": "mad-api",
            "version": app.version,
            "api": 1,
            "guard": s.settings.guard_required,
            "semantic": s.kb.semantic,
            "roles": [r for r in ("plan", "work", "code", "vision") if s.router.chain(r)],
            "events": "nats" if s.settings.nats_url else "memory",
            "approvalTtlS": s.settings.approval_ttl_s,
            "mcp": len(s.mcp.connections) if s.mcp is not None else 0,
            "repos": len(s.code.repos.repos) if s.code is not None else 0,
            "media": {
                "image": s.brain.media is not None,
                "video": s.brain.media is not None,
                "vision": bool(s.router.chain("vision")),
            },
        }

    @app.get("/v1/me")
    async def me(emp: Employee = Depends(employee)) -> dict[str, Any]:
        dept = svc().store.department(emp.department_id)
        return {
            "id": emp.id,
            "name": emp.name,
            "role": emp.role,
            "department": dept.name if dept else "",
            "tokenExpiresAt": emp.expires_at,
        }

    @app.get("/v1/me/preferences")
    async def get_preferences(emp: Employee = Depends(employee)) -> dict[str, Any]:
        return svc().store.preferences(emp.id)

    @app.put("/v1/me/preferences")
    async def put_preferences(body: PreferencesIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        return svc().store.set_preferences(emp.id, body.dump())

    @app.get("/v1/memory")
    async def memory_list(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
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
            }
            for m in svc().store.memories_of(emp.id, emp.department_id)
        ]

    @app.post("/v1/goals/{goal_id}/remember")
    async def remember(goal_id: str, body: RememberIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        try:
            return await svc().brain.remember(emp, goal_id, body.scope)
        except GoalError as e:
            code = 404 if "not found" in str(e) else 403 if "admins" in str(e) else 409
            raise HTTPException(code, str(e)) from e

    @app.delete("/v1/memory/{memory_id}")
    async def forget(memory_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        try:
            await svc().brain.forget(emp, memory_id)
        except GoalError as e:
            raise HTTPException(404, str(e)) from e
        return {"ok": True}

    @app.get("/v1/router")
    async def router_status(_: Employee = Depends(employee)) -> dict[str, Any]:
        return await svc().router.status()

    @app.get("/v1/agents")
    async def agents(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return svc().brain.agents(emp)

    @app.get("/v1/tokens")
    async def tokens(emp: Employee = Depends(employee)) -> dict[str, Any]:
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

    @app.post("/v1/tokens")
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

    @app.delete("/v1/tokens/{token_id}")
    async def revoke_token(token_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        if not svc().store.revoke_api_token(emp.id, token_id):
            raise HTTPException(404, "token not found")
        svc().store.audit(f"emp-{emp.id}", emp.id, "token", None, f"revoked {token_id}", actor=emp.id)
        return {"ok": True}

    @app.get("/v1/repos")
    async def repos(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """The repositories the code agent may work on for the employee's department."""
        code = svc().code
        return code.listing(emp.department_id) if code is not None else []

    @app.get("/v1/architectures")
    async def list_architectures(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """Templates for new projects; empty when MAD_PROJECTS_ROOT is not set."""
        code = svc().code
        return [a.public() for a in architectures()] if code is not None and code.projects is not None else []

    @app.post("/v1/projects")
    async def create_project(body: ProjectIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        """Creates the project (folder, template, ARCHITECTURE.md, git on main) and registers it as a
        repository of the employee's department for code goals."""
        s = svc()
        code = s.code
        if code is None or code.projects is None:
            raise HTTPException(409, "new projects are not enabled on this MAD (MAD_PROJECTS_ROOT)")
        custom = (body.custom_architecture or "").strip()
        if custom:
            # It becomes ARCHITECTURE.md, which the code agent reads: checked like any input (rule 1).
            verdict = await s.guard.check_input(f"Architecture of project {body.name}:\n{custom}")
            metrics.GUARD.labels("input", "safe" if verdict.safe else verdict.reason).inc()
            if not verdict.safe:
                raise HTTPException(
                    422,
                    "the Safety Guard could not give a verdict"
                    if verdict.reason != "unsafe"
                    else f"blocked by the Safety Guard ({', '.join(verdict.categories) or 'unsafe content'})",
                )
        try:
            cfg, arch = await code.projects.create(
                body.name, body.architecture, emp.department_id, set(code.repos.repos), custom or None
            )
        except ProjectError as e:
            raise HTTPException(422, str(e)) from e
        except GitError as e:
            log.warning("project %s: %s", body.name, e)
            raise HTTPException(500, "could not create the project's git repository") from e
        s.store.audit(
            f"emp-{emp.id}",
            emp.id,
            "project",
            None,
            f"created {body.name} ({arch.id})",
            actor=emp.id,
            department_id=emp.department_id,
        )
        return {"repo": body.name, "branch": cfg.branch, "architecture": arch.id, "commands": sorted(cfg.commands)}

    @app.get("/v1/remote-agents")
    async def remote_agents(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """External A2A agents the department may use through the `remote` agent."""
        remote = svc().remote
        return remote.status(emp.department_id) if remote is not None else []

    @app.get("/v1/mcp")
    async def mcp_servers(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """The MCP servers the employee's department may use, with their classified tools."""
        mcp = svc().mcp
        return mcp.status(emp.department_id) if mcp is not None else []

    @app.post("/v1/mcp/refresh")
    async def mcp_refresh(emp: Employee = Depends(employee)) -> dict[str, bool]:
        """Reconnects every MCP server and reloads its tools (admins only)."""
        if emp.role != "admin":
            raise HTTPException(403, "only admins can refresh the MCP servers")
        mcp = svc().mcp
        if mcp is not None:
            await mcp.refresh()
        return {"ok": True}

    @app.post("/v1/goals")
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
                client_tools=[t.model_dump() for t in body.client_tools],
            )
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

    def owned_scope(emp: Employee, goal_id: str) -> None:
        """A goal's audit is readable by its owner, also after the goal was deleted."""
        try:
            svc().brain.goal(emp, goal_id)
        except GoalError:
            entries = svc().store.audit_of(goal_id)
            if not entries or entries[0]["employeeId"] != emp.id:
                raise HTTPException(404, "goal not found") from None

    @app.get("/v1/goals/{goal_id}/audit")
    async def audit(goal_id: str, emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        owned_scope(emp, goal_id)
        return svc().store.audit_of(goal_id)

    @app.get("/v1/goals/{goal_id}/audit/verify")
    async def audit_verify(goal_id: str, emp: Employee = Depends(employee)) -> dict[str, Any]:
        owned_scope(emp, goal_id)
        return chain.verify(svc().store.audit_of(goal_id))

    @app.get("/v1/goals/{goal_id}/artifacts/{artifact_id}")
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

    @app.get("/v1/goals/{goal_id}/artifacts/{artifact_id}/content")
    async def artifact_content(goal_id: str, artifact_id: str, emp: Employee = Depends(employee)) -> Response:
        data, mime = guarded(lambda: svc().brain.artifact_bytes(emp, goal_id, artifact_id))
        return Response(
            data,
            media_type=mime,
            headers={"Content-Disposition": "inline", "X-Content-Type-Options": "nosniff", "Cache-Control": "private"},
        )

    @app.get("/v1/media")
    async def media_gallery(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        """The employee's images and videos across their goals (newest first)."""
        return svc().brain.media_of(emp)

    @app.get("/v1/pending")
    async def pending(emp: Employee = Depends(employee)) -> dict[str, Any]:
        return svc().brain.pending_of(emp)

    @app.post("/v1/questions/{qid}/reply")
    async def reply(qid: str, body: ReplyIn, emp: Employee = Depends(employee)) -> dict[str, bool]:
        return {"ok": svc().brain.answer(emp, qid, body.text.strip())}

    @app.post("/v1/client-calls/{cid}/result")
    async def client_result(cid: str, body: ClientResultIn, emp: Employee = Depends(employee)) -> dict[str, bool]:
        """MADI ran (or the employee denied) a PC action of the general chat. Once, by its owner."""
        result = json.dumps({"ok": body.ok and not body.denied, "denied": body.denied, "output": body.output})
        return {"ok": svc().brain.answer(emp, cid, result, kinds=("client",))}

    @app.post("/v1/approvals/{aid}")
    async def approve(aid: str, body: ApproveIn, emp: Employee = Depends(employee)) -> dict[str, bool]:
        return {"ok": svc().brain.answer(emp, aid, body.allow, body.action_hash)}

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
                "canWrite": can_write_kb(emp.role, s.brain.kb_write_role(emp.department_id)),
            }
        ]

    @app.get("/v1/kb/documents")
    def kb_documents(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return [
            {
                "id": d.id,
                "name": d.name,
                "chunks": d.chunks,
                "updatedAt": d.updated_at,
                "uploadedBy": d.uploaded_by,
                "trust": d.trust,
                "sha256": d.sha256,
                "canDelete": can_delete_document(emp.role, emp.id, d.uploaded_by),
            }
            for d in svc().store.documents_of(emp.department_id)
        ]

    @app.post("/v1/kb/documents")
    async def kb_upload(body: DocumentIn, emp: Employee = Depends(employee)) -> dict[str, Any]:
        s = svc()
        if not can_write_kb(emp.role, s.brain.kb_write_role(emp.department_id)):
            raise HTTPException(403, "only department admins can upload documents")
        if body.data:
            try:
                decoded = decode_file(body.data, body.mime_type)
            except DocumentError as e:
                raise HTTPException(422, str(e)) from e
            if decoded.kind != "text":
                raise HTTPException(422, "the knowledge base takes documents (PDF, DOCX, text), not images")
            body.text = decoded.text
        if not body.text.strip():
            raise HTTPException(422, "the document is empty")
        if len(body.text) > MAX_DOC_CHARS:
            raise HTTPException(413, "document too large")
        if s.settings.kb_guard:
            verdict = await s.guard.check_input(f"Document {body.name}:\n{body.text}")
            metrics.GUARD.labels("document", "safe" if verdict.safe else verdict.reason).inc()
            if not verdict.safe:
                kb_audit(emp, "guard", f"upload {body.name!r} blocked: {verdict.reason} {','.join(verdict.categories)}")
                reason = (
                    "the Safety Guard could not give a verdict"
                    if verdict.reason != "unsafe"
                    else f"blocked by the Safety Guard ({', '.join(verdict.categories) or 'unsafe content'})"
                )
                raise HTTPException(422, f"document {reason}")
        digest = hashlib.sha256(body.text.encode()).hexdigest()
        trust = "trusted" if emp.role == "admin" else "member"
        doc_id = s.store.upsert_document(emp.department_id, body.name, 0, emp.id, digest, trust)
        n = await s.kb.ingest(emp.department_id, doc_id, body.name, body.text, emp.id, trust)
        s.store.upsert_document(emp.department_id, body.name, n, emp.id, digest, trust)
        kb_audit(emp, "kb", f"upload {body.name!r} sha256={digest} chunks={n} trust={trust}")
        return {"id": doc_id, "chunks": n, "sha256": digest, "trust": trust}

    @app.delete("/v1/kb/documents/{doc_id}")
    async def kb_delete(doc_id: str, emp: Employee = Depends(employee)) -> dict[str, bool]:
        s = svc()
        doc = s.store.document(emp.department_id, doc_id)
        if doc is None:
            raise HTTPException(404, "document not found")
        if not can_delete_document(emp.role, emp.id, doc.uploaded_by):
            raise HTTPException(403, "only the uploader or a department admin can delete this document")
        s.store.delete_document(emp.department_id, doc_id)
        await s.kb.delete_document(emp.department_id, doc_id)
        kb_audit(emp, "kb", f"delete {doc.name!r} sha256={doc.sha256}")
        return {"ok": True}

    @app.post("/v1/kb/search")
    async def kb_search(body: SearchIn, emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        s = svc()
        dept = s.store.department(emp.department_id)
        hits = await s.kb.search(emp.department_id, body.query, body.k, collection_name=dept.name if dept else "")
        return [h.dump() for h in hits]

    @app.get("/v1/kb/audit")
    async def kb_audit_list(emp: Employee = Depends(employee)) -> list[dict[str, Any]]:
        return svc().store.audit_of(f"kb-{emp.department_id}")

    @app.get("/v1/events")
    async def events(
        request: Request,
        goal: str | None = None,
        after: int | None = None,
        emp: Employee = Depends(employee),
        last_event_id: str | None = Header(default=None),
    ) -> StreamingResponse:
        """All of the employee's events. Each has an `id:`; reconnect with `Last-Event-ID` (or
        `?after=<id>`) to receive what was missed. With `?goal=<id>` the stream ends when that
        goal ends."""
        bus = svc().bus
        resume = after
        if last_event_id and last_event_id.strip().isdigit():
            resume = int(last_event_id.strip())
        q = await bus.open(emp.id, resume)

        async def stream() -> AsyncIterator[str]:
            try:
                yield ": connected\n\n"
                while not await request.is_disconnected():
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15)
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    seq = getattr(ev, "seq", 0)
                    head = f"id: {seq}\n" if seq else ""
                    yield f"{head}data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                    if goal is not None and ev.get("type") == "done" and ev.get("goalId") == goal:
                        return
            finally:
                await bus.close(emp.id, q)

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    return app


def app() -> FastAPI:  # uvicorn --factory mad_api.main:app
    return create_app()
