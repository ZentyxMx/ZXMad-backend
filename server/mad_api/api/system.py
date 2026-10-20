"""Health, metrics and the public `/v1/info`."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .. import metrics
from .deps import Api


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc = api.svc

    @router.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/readyz")
    async def readyz() -> JSONResponse:
        report = await api.readiness.get()
        return JSONResponse(
            {"status": report.status},
            status_code=503 if report.status == "notReady" else 200,
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/metrics")
    async def metrics_route(authorization: str = Header(default="")) -> Response:
        expected = svc().settings.metrics_token
        if expected is None:
            raise HTTPException(404, "metrics are disabled (set MAD_METRICS_TOKEN)")
        if authorization.removeprefix("Bearer ").strip() != expected.get_secret_value():
            raise HTTPException(401, "invalid metrics token")
        return Response(metrics.render(), media_type="text/plain; version=0.0.4")

    @router.get("/v1/info")
    async def info(request: Request) -> dict[str, Any]:
        """Public: lets clients (MADI) check compatibility before asking for a token."""
        s = svc()
        return {
            "name": "mad-api",
            "version": request.app.version,
            "api": 1,
            "contracts": {
                "capabilities": 1,
                "agentTeams": 1,
                "agentSkills": 1,
                "eccSkills": 1,
                "executionEvidence": 1,
                "verifiedLearning": 1,
                "codingWorkflow": 1,
                "projectArchitect": 1,
                "manualTeams": 1,
                "readiness": 1,
            },
            "guard": s.settings.guard_required,
            "semantic": s.kb.semantic,
            "roles": [r for r in ("plan", "work", "code", "vision") if s.router.chain(r)],
            "events": "nats" if s.settings.nats_url else "memory",
            # The event stream sends `resync` when a resumed replay may have gaps (docs/api.md).
            "resync": True,
            "approvalTtlS": s.settings.approval_ttl_s,
            "mcp": len(s.mcp.connections) if s.mcp is not None else 0,
            "repos": len(s.code.repos.repos) if s.code is not None else 0,
            "media": {
                "image": s.brain.media is not None,
                "video": s.brain.media is not None,
                "vision": bool(s.router.chain("vision")),
            },
        }

    return router
