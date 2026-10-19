"""Bounded, shared dependency probes. No inference, commands, secrets or endpoint addresses."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Literal

from sqlalchemy import select

from .code.runner_client import HttpRunner
from .events import NatsEventBus
from .models import Camel, now_ms


class DependencyHealth(Camel):
    id: str
    required: bool
    status: Literal["ready", "unavailable", "notConfigured", "unknown"]
    checked_at: int | None = None


class Readiness(Camel):
    schema_version: int = 1
    status: Literal["ready", "degraded", "notReady"]
    checked_at: int
    valid_until: int
    checks: list[DependencyHealth]


class ReadinessMonitor:
    def __init__(self, services: Callable):
        self.services = services
        self._cached: Readiness | None = None
        self._until = 0.0
        self._flight: asyncio.Task | None = None
        self._database: asyncio.Task | None = None

    async def get(self) -> Readiness:
        if self._cached is not None and time.monotonic() < self._until:
            return self._cached
        # Coalesce callers; disconnecting a client does not cancel the shared probes.
        if self._flight is None or self._flight.done():
            self._flight = asyncio.create_task(self._probe())
            self._flight.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return await asyncio.shield(self._flight)

    async def _check(self, name: str, required: bool, probe: Awaitable[bool]) -> DependencyHealth:
        try:
            async with asyncio.timeout(6):
                ok = await probe
            status = "ready" if ok else "unavailable"
        except Exception:
            status = "unavailable"
        return DependencyHealth(id=name, required=required, status=status, checked_at=now_ms())

    async def _db(self) -> bool:
        def query() -> bool:
            with self.services().store.engine.connect() as conn:
                return conn.scalar(select(1)) == 1

        # A timed-out DB driver may still run in its thread. Reuse it, never grow a probe backlog.
        if self._database is None or self._database.done():
            self._database = asyncio.create_task(asyncio.to_thread(query))
            self._database.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return await asyncio.shield(self._database)

    async def _probe(self) -> Readiness:
        svc = self.services()
        started = now_ms()
        jobs = [
            self._check("database", True, self._db()),
            self._check("knowledge", True, svc.kb.client.collection_exists(svc.kb.collection)),
        ]
        checks = []
        endpoint_checks: dict[tuple[str, str], asyncio.Task] = {}

        async def models(endpoints) -> bool:
            results = await asyncio.gather(
                *(asyncio.shield(endpoint_checks[(e.url, e.model)]) for e in endpoints), return_exceptions=True
            )
            return any(result is True for result in results)

        for role in ("plan", "work", "guard", "embed", "code", "vision"):
            required = role in ("plan", "guard") or (role == "embed" and svc.kb.semantic)
            endpoints = svc.router.chain(role)
            if not endpoints:
                checks.append(DependencyHealth(id=role, required=required, status="notConfigured"))
                continue
            for ep in endpoints:
                key = (ep.url, ep.model)
                if key not in endpoint_checks:
                    # health only lists served models; it never generates tokens.
                    endpoint_checks[key] = asyncio.create_task(svc.llm.health(ep))
            jobs.append(self._check(role, required, models(endpoints)))
        try:
            checks += await asyncio.gather(*jobs)
        finally:
            for job in endpoint_checks.values():
                if not job.done():
                    job.cancel()
            await asyncio.gather(*endpoint_checks.values(), return_exceptions=True)
        if isinstance(svc.bus, NatsEventBus):
            connected = svc.bus.nc is not None and svc.bus.nc.is_connected
            checks.append(
                DependencyHealth(
                    id="events", required=True, status="ready" if connected else "unavailable", checked_at=now_ms()
                )
            )
        else:
            checks.append(DependencyHealth(id="events", required=True, status="ready", checked_at=now_ms()))
        runner = svc.code.runner if svc.code is not None else None
        if isinstance(runner, HttpRunner):

            async def runner_health() -> bool:
                response = await runner.http.get(f"{runner.url}/healthz", timeout=4)
                return response.status_code == 200 and response.json().get("status") == "ok"

            checks.append(await self._check("runner", False, runner_health()))
        else:
            checks.append(
                DependencyHealth(id="runner", required=False, status="unknown" if runner else "notConfigured")
            )
        # Optional providers with no safe health endpoint are explicitly unverified.
        checks.append(
            DependencyHealth(
                id="media", required=False, status="unknown" if svc.brain.media is not None else "notConfigured"
            )
        )
        checks.append(
            DependencyHealth(
                id="integrations", required=False, status="unknown" if svc.mcp is not None else "notConfigured"
            )
        )
        status = "ready"
        if any(c.required and c.status != "ready" for c in checks):
            status = "notReady"
        elif any(not c.required and c.status in ("unavailable", "unknown") for c in checks):
            status = "degraded"
        self._cached = Readiness(
            status=status, checked_at=started, valid_until=now_ms() + 30_000, checks=sorted(checks, key=lambda c: c.id)
        )
        self._until = time.monotonic() + 30
        return self._cached
