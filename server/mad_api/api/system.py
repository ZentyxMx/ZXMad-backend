"""Health, metrics and the public `/v1/info`."""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .. import metrics
from ..contracts import API_VERSION, CONTRACT_VERSIONS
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
        given = authorization.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(given.encode(), expected.get_secret_value().encode()):
            raise HTTPException(401, "invalid metrics token")
        return Response(metrics.render(), media_type="text/plain; version=0.0.4")

    @router.get("/v1/info")
    async def info(request: Request) -> dict[str, Any]:
        """Public: lets clients (MADI) check compatibility before asking for a token."""
        s = svc()
        return {
            "name": "mad-api",
            "version": request.app.version,
            "api": API_VERSION,
            "contracts": dict(CONTRACT_VERSIONS),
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
                "video": s.brain.media is not None and s.brain.media.supports_video,
                "vision": bool(s.router.chain("vision")),
            },
        }

    return router
