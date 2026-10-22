"""Durable approvals, questions and client calls (HITL, docs/plan-maestro.md §10).

An item is stored before anyone hears about it, so it survives a lost connection and can be
decided through any API process. It belongs to the goal's owner, is single-use and expires
(expired counts as "no"); an approval is bound to the hash of its action.

The goal's state and its events stay with the Brain; this module only keeps the items and waits
for their decision.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .config import Settings
from .events import EventBus
from .models import Goal, now_ms
from .policy import Action
from .store import Employee, Store

# How often a waiting approval looks for a decision taken through another API process.
DECISION_POLL_S = 2.0
# A PC action waits this long for MADI (no answer = nothing done).
CLIENT_TTL_S = 600


class Outcome(StrEnum):
    """What the Action Gate decided about one action."""

    ALLOWED = "allowed"  # the policy lets it run on its own
    APPROVED = "approved"  # the employee approved it
    DENIED = "denied"  # the policy never allows it at this autonomy level
    NOT_APPROVED = "not_approved"  # the employee denied it, or it expired or was cancelled

    @property
    def ok(self) -> bool:
        return self in (Outcome.ALLOWED, Outcome.APPROVED)


@dataclass
class Pending:
    view: dict[str, Any]
    goal_id: str
    owner_id: str
    future: asyncio.Future[Any]


class Approvals:
    def __init__(self, store: Store, bus: EventBus, settings: Settings):
        self.store = store
        self.bus = bus
        self.s = settings
        # Items this process waits for; their decision arrives through `answer` or the store.
        self.local: dict[str, Pending] = {}

    def open(
        self,
        goal: Goal,
        task_id: str | None,
        kind: str,
        payload: dict[str, Any],
        action: Action | None = None,
        ttl_s: int | None = None,
    ) -> dict[str, Any]:
        """Stores a new item and returns the card clients show."""
        prefix = {"approval": "ap", "client": "cc"}.get(kind, "q")
        pid = f"{prefix}-{uuid.uuid4().hex[:16]}"
        created = now_ms()
        expires = created + (ttl_s or self.s.approval_ttl_s) * 1_000
        action_hash = action.hash(goal.id) if action is not None else ""
        view: dict[str, Any] = {
            "id": pid,
            "goalId": goal.id,
            "taskId": task_id,
            "createdAt": created,
            "expiresAt": expires,
            **payload,
        }
        if action is not None:
            view |= {
                "actionHash": action_hash,
                "action": action.summary,
                "actor": action.actor,
                "actionClass": action.cls.value,
                "risk": payload.get("risk", action.effective_risk.label),
            }
        self.store.open_pending(pid, goal.id, goal.owner_id, task_id, kind, view, expires, action_hash)
        self.local[pid] = Pending(view, goal.id, goal.owner_id, asyncio.get_running_loop().create_future())
        return view

    async def wait(self, view: dict[str, Any], kind: str, cancelled: asyncio.Event) -> tuple[Any, str]:
        """Waits for the owner's answer, the goal's cancellation or the expiry. Returns the
        answer (None unless decided) and how it ended: decided, expired or cancelled."""
        pid, expires = view["id"], view["expiresAt"]
        fut = self.local[pid].future
        result: Any = None
        outcome = "expired"
        waiter = asyncio.ensure_future(cancelled.wait())
        try:
            while True:
                remaining = expires / 1_000 - now_ms() / 1_000
                if remaining <= 0:
                    self.store.close_pending(pid, "expired")
                    break
                done, _ = await asyncio.wait(
                    {fut, waiter}, timeout=min(DECISION_POLL_S, remaining), return_when=asyncio.FIRST_COMPLETED
                )
                if fut in done and not fut.cancelled():
                    result, outcome = fut.result(), "decided"
                    break
                if waiter in done:
                    self.store.close_pending(pid, "cancelled")
                    outcome = "cancelled"
                    break
                item = self.store.pending_item(pid)
                if item is not None and item.status != "pending":
                    # Decided through another API process.
                    outcome = "decided" if item.status in ("approved", "denied", "answered") else item.status
                    result = item.status == "approved" if kind == "approval" else item.answer
                    break
        finally:
            waiter.cancel()
            self.local.pop(pid, None)
        return result, outcome

    def answer(
        self,
        employee: Employee,
        pending_id: str,
        value: Any,
        action_hash: str | None = None,
        kinds: tuple[str, ...] = ("approval", "question"),
        *,
        require_hash: bool = False,
    ) -> bool:
        """Decides an approval (`value` is a bool) or answers a question (`value` is text). Only
        the owner, only once, only before it expires; with `action_hash`, only if it matches
        what the card showed. `require_hash` (external clients): a card with an action is only
        decided with its hash."""
        item = self.store.pending_item(pending_id)
        if item is None or item.owner_id != employee.id or item.status != "pending" or item.kind not in kinds:
            return False
        if item.action_hash and (action_hash or require_hash) and action_hash != item.action_hash:
            return False
        if item.kind == "approval":
            status, text = ("approved" if value is True else "denied"), None
        else:
            status, text = "answered", str(value or "")
        if not self.store.decide_pending(pending_id, employee.id, status, text):
            return False
        local = self.local.get(pending_id)
        if local is not None and not local.future.done():
            local.future.set_result(value is True if item.kind == "approval" else value)
        if item.kind == "approval":
            g = self.store.load_goal(item.goal_id)
            if g is not None:
                entry = self.store.audit(
                    g.id,
                    employee.id,
                    "approval",
                    item.task_id,
                    f"{item.view.get('kind', 'approval')} {status} by the employee (hash {item.action_hash[:16]})",
                    actor=employee.id,
                    department_id=g.department_id,
                )
                self.bus.domain("mad.audit.recorded", entry)
        return True

    def cancel_goal(self, goal_id: str) -> None:
        """Ends every open item of a cancelled goal: nothing it asked for can still be approved."""
        for p in list(self.local.values()):
            if p.goal_id == goal_id and not p.future.done():
                p.future.set_result(None)
        self.store.close_pending_of_goal(goal_id, "cancelled")

    def of(self, owner_id: str) -> dict[str, list[dict[str, Any]]]:
        mine = self.store.pending_of(owner_id)
        return {
            "approvals": [p.view for p in mine if p.kind == "approval"],
            "questions": [p.view for p in mine if p.kind == "question"],
            "clientCalls": [p.view for p in mine if p.kind == "client"],
        }
