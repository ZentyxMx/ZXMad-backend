"""Policy Engine: what may run on its own, what needs the employee's approval and what never runs.

Every action an agent or a request can take is classified (READ, WRITE, DESTRUCTIVE, ADMIN,
EXTERNAL_SIDE_EFFECT) and gets a risk level. The goal's autonomy level decides:

- advisor: only READ runs; MAD proposes and the employee executes the plan.
- assistant: low and medium risk run; high risk asks.
- autonomous: up to high risk runs within the granted permissions.
- critical risk (secrets, production, payments, destructive, admin, outside the allowlist,
  exfiltration, permission changes) always asks or is denied, whatever the level.

Permissions belong to tools and to this engine, never to a model.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from typing import Any


class Risk(IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3
    CRITICAL = 4

    @property
    def label(self) -> str:
        return self.name.lower()

    @classmethod
    def parse(cls, value: str) -> Risk:
        return cls[value.strip().upper()]


class ActionClass(StrEnum):
    READ = "READ"
    WRITE = "WRITE"
    DESTRUCTIVE = "DESTRUCTIVE"
    ADMIN = "ADMIN"
    EXTERNAL_SIDE_EFFECT = "EXTERNAL_SIDE_EFFECT"


CLASS_RISK: dict[ActionClass, Risk] = {
    ActionClass.READ: Risk.LOW,
    ActionClass.WRITE: Risk.MEDIUM,
    ActionClass.EXTERNAL_SIDE_EFFECT: Risk.HIGH,
    ActionClass.DESTRUCTIVE: Risk.CRITICAL,
    ActionClass.ADMIN: Risk.CRITICAL,
}

# Tags that no autonomy level skips.
NEVER_BYPASS = frozenset(
    {
        "secrets",
        "production",
        "payment",
        "destructive",
        "outside_allowlist",
        "exfiltration",
        "permissions",
        "admin",
        "deploy",
        "publish",
        "push",
    }
)


class Decision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class Action:
    """Something about to happen, as the employee will see it on an approval card."""

    kind: str  # task | tool | command | kb.write | kb.delete …
    cls: ActionClass
    actor: str  # agent id or "employee"
    target: str  # what it acts on (task id, tool name, document…)
    summary: str  # one line for the card
    risk: Risk | None = None  # None = from the class
    tags: frozenset[str] = field(default_factory=frozenset)
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def effective_risk(self) -> Risk:
        risk = max(self.risk or Risk.LOW, CLASS_RISK[self.cls])
        return Risk.CRITICAL if self.tags & NEVER_BYPASS else risk

    def hash(self, scope: str) -> str:
        """Binds an approval to exactly this action in this goal: a different action has a
        different hash, so an approval can never be reused for it."""
        canonical = json.dumps(
            {
                "scope": scope,
                "kind": self.kind,
                "class": self.cls.value,
                "actor": self.actor,
                "target": self.target,
                "summary": self.summary,
                "tags": sorted(self.tags),
                "detail": self.detail,
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()


def decide(action: Action, autonomy: str, granted: frozenset[str] = frozenset()) -> Decision:
    """`granted`: permissions the employee pre-authorized for the autonomous level."""
    risk = action.effective_risk
    if risk == Risk.CRITICAL:
        return Decision.ASK
    if autonomy == "advisor":
        return Decision.ALLOW if action.cls == ActionClass.READ else Decision.DENY
    if autonomy == "autonomous":
        if risk <= Risk.MEDIUM:
            return Decision.ALLOW
        needed = set(action.detail.get("permissions", []))
        return Decision.ALLOW if needed <= granted else Decision.ASK
    # assistant (default)
    return Decision.ALLOW if risk <= Risk.MEDIUM else Decision.ASK


def can_write_kb(role: str, write_role: str) -> bool:
    return role == "admin" or write_role == "member"


def can_delete_document(role: str, employee_id: str, uploaded_by: str) -> bool:
    return role == "admin" or employee_id == uploaded_by
