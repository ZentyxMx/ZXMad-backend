"""MAD API (FastAPI), the entry to the Control Plane. Employees authenticate with
`Authorization: Bearer mad_…`; every route works only on the caller's goals and department.
Events stream as SSE with ids, so clients can resume with `Last-Event-ID`."""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from qdrant_client import AsyncQdrantClient

from . import a2a_server, admin_api, metrics, tracing
from .a2a_client import RemoteAgents
from .a2a_client import load as load_agents
from .agents import AgentRunner, ToolLoopRunner
from .api import Api, build_routers
from .automations import AutomationEngine
from .brain import Brain
from .code.claude import HttpClaude, LocalClaude
from .code.exec import Limits
from .code.repos import load as load_repos
from .code.runner_client import HttpRunner
from .code.service import CodeService
from .config import Settings, get_settings
from .document_engine import DocumentEngine
from .events import EventBus, build_bus
from .guard import SafetyGuard
from .integrations import CredentialVault, IntegrationManager
from .llm import OpenAICompat
from .mcp_client import McpManager
from .mcp_config import load as load_mcp
from .mcp_server import ALL_SCOPES, Principal, auth_app, build_mcp
from .media import NvidiaMedia, ObservedMedia
from .media_comfy import ComfyMedia, load_workflow
from .memory import Memory
from .model_gate import ModelGate, OpenGate
from .rag import KnowledgeBase
from .releases import ReleaseService
from .router import Router
from .seal import sealed_client
from .store import Employee, Store
from .voice import VoiceEngine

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
    releases: ReleaseService | None = None
    documents: DocumentEngine | None = None
    automations: AutomationEngine | None = None
    integrations: IntegrationManager | None = None
    voice: VoiceEngine | None = None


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
    gate = ModelGate(settings.model_limits, settings.model_default) if settings.model_registry_enabled else OpenGate()
    llm = OpenAICompat(http or sealed_client(settings), settings.vllm_key(), gate)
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
    guard = SafetyGuard(
        llm, settings.guard, settings.guard_required, timeout_s=settings.guard_timeout_s, fmt=settings.guard_format
    )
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
                # Out of the volume mad-runner shares (see code/projects.py).
                seal_key_path=artifacts_dir / ".projects-key",
            )
            # The cloud code model (rule 3 exception, 2026-10-14): where the operator allows it.
            code.cloud = settings.code_cloud_enabled
            code.cloud_projects = settings.code_cloud_projects
    memory = (
        Memory(
            client,
            store,
            settings.memory_collection,
            embed=embed,
            ttl_days=settings.memory_ttl_days,
            half_life_days=settings.memory_half_life_days,
        )
        if settings.memory_enabled
        else None
    )
    if remote is None:
        agents = load_agents(settings.a2a_agents)
        remote = RemoteAgents(agents) if agents.agents else None
    media: ObservedMedia | None = None
    if settings.comfyui_enabled:
        if not settings.comfyui_workflow:
            raise RuntimeError("MAD_COMFYUI_ENABLED needs MAD_COMFYUI_WORKFLOW (a workflow in API format)")
        media = ComfyMedia(
            llm.http,
            settings.comfyui_url,
            load_workflow(settings.comfyui_workflow),
            poll_timeout_s=settings.media_poll_timeout_s,
            max_bytes=settings.max_media_bytes,
            store=store,
        )
    elif settings.media_enabled:
        media = NvidiaMedia(
            llm.http,
            settings.media_key(),
            settings.media_url,
            settings.media_status_url,
            settings.image_model,
            settings.video_model,
            settings.media_poll_timeout_s,
            store=store,
        )
    brain = Brain(
        settings,
        store,
        kb,
        llm,
        router,
        guard,
        runner or ToolLoopRunner(llm),
        events,
        artifacts_dir,
        mcp,
        code,
        media,
        remote,
        memory,
    )
    releases = None
    if code is not None:
        deploy_runner = (
            HttpRunner(
                settings.deploy_runner_url,
                settings.deploy_runner_token.get_secret_value() if settings.deploy_runner_token else "",
            )
            if settings.deploy_runner_url
            else None
        )
        releases = ReleaseService(settings, store, code, brain.approvals, events, deploy_runner)
    # Connectors reach only the connected site on an allowed host (integrations.py), with their own client.
    integrations = IntegrationManager(
        store,
        CredentialVault(settings.secrets_key.get_secret_value() if settings.secrets_key else None),
        httpx.AsyncClient(),
        frozenset(h.strip().lower() for h in settings.integration_hosts if h.strip()),
    )
    brain.integrations = integrations
    return Services(
        settings,
        store,
        kb,
        llm,
        router,
        brain,
        guard,
        events,
        mcp,
        code,
        remote=remote,
        memory=memory,
        releases=releases,
        documents=DocumentEngine(store, brain.workspace.root),
        integrations=integrations,
        voice=VoiceEngine(settings),
        automations=AutomationEngine(
            store,
            brain,
            enabled=settings.automations_enabled and settings.role != "api",
            tick_s=settings.automation_tick_s,
            light=settings.work is not None,
        ),
    )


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
        if svc.settings.role != "all" and not svc.settings.nats_url:
            # Split API and runner processes only share events through NATS.
            raise RuntimeError(f"MAD_ROLE={svc.settings.role} needs MAD_NATS_URL")
        svc.store.migrate()
        tracing.setup(svc.settings.otel_endpoint or None, svc.settings.instance_id, svc.settings.role)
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
        if svc.automations is not None:
            svc.automations.start()
        if svc.releases is not None:
            svc.releases.recover()
        holder["svc"] = svc
        mcp_holder["server"] = build_mcp(svc.brain)
        mcp_holder["app"] = mcp_holder["server"].streamable_http_app()
        try:
            async with mcp_holder["server"].session_manager.run():
                yield
        finally:
            if "readiness" in api.__dict__:
                await api.readiness.close()
            if svc.releases is not None:
                await svc.releases.stop()
            if svc.automations is not None:
                await svc.automations.stop()
            await svc.brain.stop()
            if svc.mcp is not None:
                await svc.mcp.stop()
            await svc.bus.stop()
            tracing.shutdown()

    app = FastAPI(title="MAD API", version="0.2.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings0.cors_origins,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "Last-Event-ID"],
    )

    def svc() -> Services:
        return holder["svc"]

    def allow(employee_id: str) -> bool:
        """The request limit: per process, or shared by all of them through the database."""
        s = svc()
        if s.settings.rate_limit_shared and s.settings.rate_limit_per_min > 0:
            return s.store.hit(employee_id, s.settings.rate_limit_per_min)
        return limiter.allow(employee_id)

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
        if not allow(emp.id):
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
        if not allow(emp.id):
            metrics.HTTP_LIMITED.inc()
            raise HTTPException(429, "too many requests; try again in a minute")
        return emp

    app.include_router(admin_api.build_router(svc, employee))
    api = Api(svc, employee)
    for router in build_routers(api):
        app.include_router(router)

    return app


def app() -> FastAPI:  # uvicorn --factory mad_api.main:app
    return create_app()
