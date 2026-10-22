"""Bounded, shared dependency probes. No inference, commands, secrets or endpoint addresses."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Literal

from sqlalchemy import select

from .code.runner_client import HttpRunner
from .events import NatsEventBus
from .media import ObservedMedia
from .models import Camel, now_ms

log = logging.getLogger("mad.readiness")
PROBE_TIMEOUT_S = 6
CACHE_TTL_MS = 30_000
HealthReason = Literal[
    "available",
    "probeFailed",
    "timeout",
    "notConfigured",
    "noSafeProbe",
    "notObserved",
    "observationExpired",
    "executionObserved",
    "connectionObserved",
    "fallbackAvailable",
]


class DependencyHealth(Camel):
    id: str
    required: bool
    status: Literal["ready", "unavailable", "notConfigured", "unknown"]
    checked_at: int | None = None
    method: Literal["probe", "observation", "none"] = "none"
    valid_until: int | None = None
    reason: HealthReason | None = None
    duration_ms: int | None = None


class Readiness(Camel):
    schema_version: int = 1
    status: Literal["ready", "degraded", "notReady"]
    checked_at: int
    valid_until: int
    checks: list[DependencyHealth]
    scope: Literal["process"] = "process"
    process_role: Literal["all", "api", "worker"] = "all"


class ReadinessMonitor:
    def __init__(self, services: Callable):
        self.services = services
        self._cached: Readiness | None = None
        self._until = 0.0
        self._flight: asyncio.Task | None = None
        self._database: asyncio.Task | None = None
        self._signature: tuple | None = None

    def _cache_signature(self) -> tuple:
        """Only local state; never perform I/O or resolve credentials for cache validation."""
        svc = self.services()
        media = svc.brain.media
        observations = (
            tuple(
                (c.status, c.checked_at, c.valid_until) if c else None
                for c in (media.health("image"), media.health("video"))
            )
            if isinstance(media, ObservedMedia)
            else ()
        )
        connections = (
            tuple((name, id(c), id(c.session), c.status) for name, c in svc.mcp.connections.items()) if svc.mcp else ()
        )
        remote = tuple((name, id(cfg)) for name, cfg in svc.remote.config.agents.items()) if svc.remote else ()
        endpoints = tuple(
            (role, tuple((ep.url, ep.model) for ep in svc.router.chain(role)))
            for role in ("plan", "work", "guard", "embed", "code", "vision")
        )
        bus = svc.bus
        connected = bool(bus.nc and bus.nc.is_connected) if isinstance(bus, NatsEventBus) else True
        cloud = svc.settings.code_cloud
        return (
            id(svc),
            id(media),
            id(svc.llm),
            id(svc.kb.client),
            svc.kb.collection,
            id(svc.code.runner) if svc.code else None,
            observations,
            connections,
            remote,
            endpoints,
            connected,
            svc.settings.role,
            svc.kb.semantic,
            svc.settings.code_cloud_enabled,
            cloud.url,
            cloud.model,
        )

    async def get(self) -> Readiness:
        if self._cached is not None and time.monotonic() < self._until and self._signature == self._cache_signature():
            return self._cached
        # Coalesce callers; disconnecting a client does not cancel the shared probes.
        if self._flight is None or self._flight.done():
            self._flight = asyncio.create_task(self._probe())
            self._flight.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        return await asyncio.shield(self._flight)

    async def close(self) -> None:
        """Stop async probes before dependencies close. A DB driver's running thread may finish later."""
        self._cached = None
        self._signature = None
        self._until = 0.0
        flight, self._flight = self._flight, None
        if flight is not None:
            flight.cancel()
            await asyncio.gather(flight, return_exceptions=True)
        # Keep the shielded DB task referenced: a non-cancellable driver cannot create a backlog.

    async def _check(self, name: str, required: bool, probe: Callable[[], Awaitable[bool]]) -> DependencyHealth:
        started = time.monotonic()
        try:
            async with asyncio.timeout(PROBE_TIMEOUT_S):
                ok = await probe()
            status = "ready" if ok is True else "unavailable"
            reason = "available" if ok is True else "probeFailed"
        except TimeoutError:
            status, reason = "unavailable", "timeout"
        except Exception:
            status, reason = "unavailable", "probeFailed"
        checked = now_ms()
        return DependencyHealth(
            id=name,
            required=required,
            status=status,
            checked_at=checked,
            method="probe",
            valid_until=checked + CACHE_TTL_MS,
            reason=reason,
            duration_ms=max(0, int((time.monotonic() - started) * 1_000)),
        )

    @staticmethod
    def _missing(name: str, required: bool = False, *, configured: bool = False) -> DependencyHealth:
        return DependencyHealth(
            id=name,
            required=required,
            status="unknown" if configured else "notConfigured",
            reason="noSafeProbe" if configured else "notConfigured",
        )

    def _media(self, media) -> list[DependencyHealth]:
        checks = []
        for capability in ("image", "video"):
            observation = media.health(capability) if isinstance(media, ObservedMedia) else None
            checks.append(
                DependencyHealth(
                    id=f"media.{capability}",
                    required=False,
                    status=observation.status if observation else "unknown" if media is not None else "notConfigured",
                    checked_at=observation.checked_at if observation else None,
                    valid_until=observation.valid_until if observation else None,
                    method="observation" if observation else "none",
                    reason=(
                        "observationExpired"
                        if observation and time.monotonic() >= observation.deadline
                        else "executionObserved"
                        if observation
                        else "notObserved"
                        if media is not None
                        else "notConfigured"
                    ),
                )
            )
        status = (
            "notConfigured"
            if media is None
            else "unavailable"
            if any(c.status == "unavailable" for c in checks)
            else "ready"
            if all(c.status == "ready" for c in checks)
            else "unknown"
        )
        checks.append(DependencyHealth(id="media", required=False, status=status))
        return checks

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
        signature = self._cache_signature()
        started = now_ms()
        jobs = [
            self._check("database", True, self._db),
            self._check("knowledge", True, lambda: svc.kb.client.collection_exists(svc.kb.collection)),
        ]
        checks = []
        if svc.mcp is not None and svc.mcp.connections:
            jobs.append(self._check("integrations", False, svc.mcp.health))
        else:
            checks.append(self._missing("integrations"))
        if svc.remote is not None and svc.remote.config.agents:
            jobs.append(self._check("remote", False, svc.remote.health))
        else:
            checks.append(self._missing("remote"))
        endpoint_checks: dict[tuple[str, str], asyncio.Task] = {}

        async def models(role: str, required: bool, endpoints) -> DependencyHealth:
            begin = time.monotonic()
            results = await asyncio.gather(*(asyncio.shield(endpoint_checks[(e.url, e.model)]) for e in endpoints))
            healthy = next((i for i, result in enumerate(results) if result.status == "ready"), None)
            chosen = results[healthy] if healthy is not None else results[0]
            # Each endpoint has its own timeout; an unavailable primary cannot erase a healthy fallback.
            return chosen.model_copy(
                update={
                    "id": role,
                    "required": required,
                    "reason": "fallbackAvailable" if healthy is not None and healthy > 0 else chosen.reason,
                    "duration_ms": max(0, int((time.monotonic() - begin) * 1_000)),
                }
            )

        for role in ("plan", "work", "guard", "embed", "code", "vision", "code.cloud"):
            required = role in ("plan", "guard") or (role == "embed" and svc.kb.semantic)
            if role == "code.cloud":
                endpoints = [svc.settings.code_cloud] if svc.settings.code_cloud_enabled else []
            else:
                endpoints = svc.router.chain(role)
            if not endpoints:
                checks.append(self._missing(role, required))
                continue
            for ep in endpoints:
                key = (ep.url, ep.model)
                if key not in endpoint_checks:
                    # health only lists served models; it never generates tokens.
                    endpoint_checks[key] = asyncio.create_task(
                        self._check("model", False, lambda endpoint=ep: svc.llm.health(endpoint))
                    )
            jobs.append(models(role, required, endpoints))
        runner = svc.code.runner if svc.code is not None else None
        if isinstance(runner, HttpRunner):

            async def runner_health() -> bool:
                async with runner.http.stream("GET", f"{runner.url}/healthz", timeout=4) as response:
                    if response.status_code != 200:
                        return False
                    content = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=4_096):
                        content.extend(chunk)
                        if len(content) > 16_384:
                            return False
                    body = json.loads(content)
                    return isinstance(body, dict) and body.get("status") == "ok"

            jobs.append(self._check("runner", False, runner_health))
        else:
            checks.append(self._missing("runner", configured=runner is not None))
        try:
            checks += await asyncio.gather(*jobs)
        finally:
            for job in endpoint_checks.values():
                if not job.done():
                    job.cancel()
            await asyncio.gather(*endpoint_checks.values(), return_exceptions=True)
        connected = bool(svc.bus.nc and svc.bus.nc.is_connected) if isinstance(svc.bus, NatsEventBus) else True
        observed = now_ms()
        checks.append(
            DependencyHealth(
                id="events",
                required=True,
                status="ready" if connected else "unavailable",
                checked_at=observed,
                valid_until=observed + CACHE_TTL_MS,
                method="observation",
                reason="connectionObserved",
            )
        )
        media = svc.brain.media
        if isinstance(media, ObservedMedia):
            try:
                # What the other API/worker processes observed (P6-01), bounded like a probe.
                async with asyncio.timeout(PROBE_TIMEOUT_S):
                    await asyncio.to_thread(media.load_shared)
            except Exception:
                log.warning("shared media observations unavailable", exc_info=True)
        checks.extend(self._media(media))
        status = "ready"
        if any(c.required and c.status != "ready" for c in checks):
            status = "notReady"
        elif any(not c.required and c.status in ("unavailable", "unknown") for c in checks):
            status = "degraded"
        completed = now_ms()
        # A cached report must never outlive a successful probe or passive observation.
        valid_until = min(
            [completed + CACHE_TTL_MS]
            + [c.valid_until for c in checks if c.valid_until is not None and c.status in ("ready", "unavailable")]
        )
        self._cached = Readiness(
            status=status,
            checked_at=started,
            valid_until=max(started, valid_until),
            checks=sorted(checks, key=lambda c: c.id),
            process_role=svc.settings.role,
        )
        self._signature = signature
        self._until = time.monotonic() + max(0, (valid_until - completed) / 1_000)
        return self._cached
