"""The employee's events as SSE, with ids for `Last-Event-ID`."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import StreamingResponse

from ..store import Employee
from .deps import Api


def resume_point(after: int | None, last_event_id: str | None) -> int | None:
    if last_event_id and last_event_id.strip().isdigit():
        return int(last_event_id.strip())
    return after


async def sse(svc: Callable[[], Any], request: Request, employee_id: str, goal: str | None, resume: int | None):
    """The employee's own events (never another's: the bus subject is theirs), from `resume` on.
    With `goal`, the stream ends when that goal ends. Shared by `/v1/events` and the Brain's runs."""
    bus = svc().bus
    q = await bus.open(employee_id, resume)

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
            await bus.close(employee_id, q)

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


def build_router(api: Api) -> APIRouter:
    router = APIRouter()
    svc, employee = api.svc, api.employee

    @router.get("/v1/events")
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
        return await sse(svc, request, emp.id, goal, resume_point(after, last_event_id))

    return router
