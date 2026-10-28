"""The `/v1` HTTP API, one router per resource. Every route works only on the caller's goals and
department; the Brain and the Control Plane decide, the routes only translate.

Routes that only read the store are plain `def`: FastAPI runs them in its thread pool, so a slow
query never holds up the event loop the goals and the SSE streams run on.
"""

from __future__ import annotations

from fastapi import APIRouter

from . import account, brain, catalog, goals, hub, kb, pending, releases, stream, system, workspace
from .deps import Api


def build_routers(api: Api) -> list[APIRouter]:
    return [
        m.build_router(api)
        for m in (system, account, catalog, goals, pending, kb, releases, stream, brain, workspace, hub)
    ]


__all__ = ["Api", "build_routers"]
