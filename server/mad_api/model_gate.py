"""Model Router queues (MAD + MADI 3.0, Fase 2, docs/mad-madi-3/arquitectura.md §2).

One GPU serves every model of the own server, so MAD itself decides who gets a model and when:
- a lane per model alias with a concurrency limit (what the server can run at once) and a
  bounded queue; past the queue a call is refused at once with `LlmError("overloaded")`
  (backpressure) instead of piling up behind a busy GPU;
- waiting calls are served by priority, then in arrival order: `interactive` (a person waits in
  the chat) before `goal` (goals and their agents) before `scheduled` (automations);
- capabilities declared per alias, so a fallback only goes to a model that can do the job.

The priority travels in a context variable: `Brain._drive` sets it for a goal and every agent
and tool loop it starts inherits it. Off by default (`MAD_MODEL_REGISTRY_ENABLED=false`): then
calls go straight to the model as before.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from . import metrics

Priority = Literal["interactive", "goal", "scheduled"]
PRIORITY_ORDER: dict[Priority, int] = {"interactive": 0, "goal": 1, "scheduled": 2}

# What each role needs of a model; a model without declared capabilities is not filtered
# (configurations from before the registry keep working).
ROLE_NEEDS: dict[str, frozenset[str]] = {
    "plan": frozenset({"tools"}),
    "work": frozenset({"tools"}),
    "code": frozenset({"tools", "code"}),
    "vision": frozenset({"vision"}),
    "guard": frozenset({"guard"}),
    "embed": frozenset({"embed"}),
}

_priority: ContextVar[Priority] = ContextVar("mad_model_priority", default="goal")


def current_priority() -> Priority:
    return _priority.get()


@contextmanager
def priority(level: Priority) -> Iterator[None]:
    token = _priority.set(level)
    try:
        yield
    finally:
        _priority.reset(token)


def set_priority(level: Priority) -> None:
    """For the whole current task (and the tasks it starts): `Brain._drive` uses it per goal."""
    _priority.set(level)


class ModelLimit(BaseModel):
    """One alias of the registry (`MAD_MODEL_LIMITS='{"mad-code": {"concurrency": 1, …}}'`)."""

    concurrency: int = Field(default=4, ge=1, le=256)
    queue: int = Field(default=64, ge=0, le=10_000)
    capabilities: list[str] | None = None
    context: int | None = Field(default=None, ge=1)


@dataclass
class _Lane:
    limit: ModelLimit
    active: int = 0
    queued: int = 0
    waiters: list[tuple[int, int, asyncio.Future[None]]] = field(default_factory=list)


class ModelGate:
    def __init__(self, limits: dict[str, ModelLimit], default: ModelLimit):
        self.limits = limits
        self.default = default
        self._lanes: dict[str, _Lane] = {}
        self._seq = itertools.count()

    def limit(self, model: str) -> ModelLimit:
        return self.limits.get(model, self.default)

    def compatible(self, model: str, role: str) -> bool:
        caps = self.limit(model).capabilities
        return caps is None or ROLE_NEEDS.get(role, frozenset()) <= set(caps)

    def _lane(self, model: str) -> _Lane:
        lane = self._lanes.get(model)
        if lane is None:
            lane = self._lanes[model] = _Lane(self.limit(model))
        return lane

    @asynccontextmanager
    async def slot(self, model: str) -> AsyncIterator[None]:
        from .llm import LlmError  # llm imports this module

        lane = self._lane(model)
        level = current_priority()
        if lane.active < lane.limit.concurrency and lane.queued == 0:
            lane.active += 1
        else:
            if lane.queued >= lane.limit.queue:
                metrics.MODEL_REJECTED.labels(model, level).inc()
                raise LlmError("overloaded", f"{model}: queue full ({lane.limit.queue})")
            waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            heapq.heappush(lane.waiters, (PRIORITY_ORDER[level], next(self._seq), waiter))
            lane.queued += 1
            metrics.MODEL_QUEUED.labels(model).set(lane.queued)
            timer = metrics.Timer()
            try:
                await waiter
            except asyncio.CancelledError:
                if waiter.done() and not waiter.cancelled():
                    # The slot was handed over just as the caller gave up: pass it on.
                    self._release(lane, model)
                else:
                    waiter.cancel()
                    lane.queued -= 1
                    metrics.MODEL_QUEUED.labels(model).set(lane.queued)
                raise
            metrics.MODEL_WAIT_SECONDS.labels(model, level).observe(timer.seconds)
        metrics.MODEL_ACTIVE.labels(model).set(lane.active)
        try:
            yield
        finally:
            self._release(lane, model)

    def _release(self, lane: _Lane, model: str) -> None:
        # Hand the slot to the best waiting call (it keeps `active` as it is), or free it.
        while lane.waiters:
            _, _, waiter = heapq.heappop(lane.waiters)
            if waiter.done():
                continue  # cancelled while waiting
            lane.queued -= 1
            metrics.MODEL_QUEUED.labels(model).set(lane.queued)
            waiter.set_result(None)
            return
        lane.active -= 1
        metrics.MODEL_ACTIVE.labels(model).set(lane.active)

    def snapshot(self) -> dict[str, dict[str, object]]:
        models = sorted(set(self.limits) | set(self._lanes))
        out: dict[str, dict[str, object]] = {}
        for model in models:
            limit = self.limit(model)
            lane = self._lanes.get(model)
            out[model] = {
                "concurrency": limit.concurrency,
                "queue": limit.queue,
                "capabilities": limit.capabilities,
                "context": limit.context,
                "active": lane.active if lane else 0,
                "queued": lane.queued if lane else 0,
            }
        return out


class OpenGate:
    """The registry off: no limits, every model compatible."""

    @asynccontextmanager
    async def slot(self, model: str) -> AsyncIterator[None]:
        yield

    def compatible(self, model: str, role: str) -> bool:
        return True

    def snapshot(self) -> dict[str, dict[str, object]]:
        return {}
