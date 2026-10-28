"""Role → model routing over the local vLLM pool, with health checks and fallbacks.

Roles: `plan` (planning, synthesis, verification), `work` (retrieval agents), `code`
(the code agent; by the owner's decision always the configured uncensored Qwen), `vision`,
`guard`, `embed`. A role whose servers are all down raises `RouterUnavailable` instead of
silently using another model family.
"""

from __future__ import annotations

import time

from .config import Endpoint, Settings
from .llm import OpenAICompat
from .model_gate import ModelGate, OpenGate

HEALTH_TTL_S = 20.0


class RouterUnavailable(Exception):
    def __init__(self, role: str):
        super().__init__(f"no healthy model server for role '{role}'")
        self.role = role


class Router:
    def __init__(self, settings: Settings, llm: OpenAICompat, clock=time.monotonic):
        self.settings = settings
        self.llm = llm
        self.clock = clock
        # Capabilities for fallbacks (model_gate.py); any client without queues: every model fits.
        self.gate: ModelGate | OpenGate = getattr(llm, "gate", None) or OpenGate()
        self._health: dict[tuple[str, str], tuple[float, bool]] = {}

    def chain(self, role: str) -> list[Endpoint]:
        s = self.settings
        chains: dict[str, list[Endpoint | None]] = {
            "plan": [s.plan],
            "work": [s.work, s.plan],
            "code": [s.code if s.code_enabled else None],
            "vision": [s.vision],
            "guard": [s.guard],
            "embed": [s.embed],
        }
        if role not in chains:
            raise ValueError(f"unknown role {role}")
        # A fallback only goes to a model whose declared capabilities cover the role (model_gate.py).
        return [e for e in chains[role] if e is not None and self.gate.compatible(e.model, role)]

    async def healthy(self, ep: Endpoint) -> bool:
        key = (ep.url, ep.model)
        cached = self._health.get(key)
        now = self.clock()
        if cached and now - cached[0] < HEALTH_TTL_S:
            return cached[1]
        ok = await self.llm.health(ep)
        self._health[key] = (now, ok)
        return ok

    async def pick(self, role: str, *, strict: bool = False) -> Endpoint:
        configured = getattr(self.settings, role, None)
        eps = (
            (
                [configured]
                if configured
                and (role != "code" or self.settings.code_enabled)
                and self.gate.compatible(configured.model, role)
                else []
            )
            if strict
            else self.chain(role)
        )
        for ep in eps:
            if await self.healthy(ep):
                return ep
        raise RouterUnavailable(role)

    def mark_down(self, ep: Endpoint) -> None:
        self._health[(ep.url, ep.model)] = (self.clock(), False)

    async def status(self) -> dict[str, dict[str, object]]:
        out: dict[str, dict[str, object]] = {}
        for role in ("plan", "work", "code", "vision", "guard", "embed"):
            eps = self.chain(role)
            out[role] = {
                "configured": bool(eps),
                "models": [e.model for e in eps],
                "healthy": [await self.healthy(e) for e in eps],
            }
        return out
