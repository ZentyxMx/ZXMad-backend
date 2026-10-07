"""Department governance (phase 11.8): each department's admins tighten MAD's global settings
for their department. A department policy can only restrict: a higher autonomy, a disabled
agent turned back on or a budget above the global one is never granted by it.
"""

from __future__ import annotations

from typing import Literal

from pydantic import ConfigDict, Field

from .models import Camel

AUTONOMY_ORDER = ("advisor", "assistant", "autonomous")


class DepartmentPolicy(Camel):
    # Highest autonomy a goal of this department may run with.
    max_autonomy: Literal["advisor", "assistant", "autonomous"] = "autonomous"
    # Agents this department does not use (never offered to the planner).
    disabled_agents: list[str] = Field(default_factory=list, max_length=50)
    # Daily limits (None = the global setting). Department limits are hard.
    daily_token_budget: int | None = Field(default=None, ge=1_000)
    daily_usd_budget: float | None = Field(default=None, ge=0)
    employee_daily_token_budget: int | None = Field(default=None, ge=1_000)
    # Who may upload to the knowledge base and share decisions (None = the global setting).
    kb_write_role: Literal["member", "admin"] | None = None

    model_config = ConfigDict(**Camel.model_config, extra="forbid")


def clamp_autonomy(requested: str, maximum: str) -> str:
    if AUTONOMY_ORDER.index(requested) > AUTONOMY_ORDER.index(maximum):
        return maximum
    return requested


def stricter(policy_value: float | None, global_value: float) -> float:
    """A department budget can only lower the global one (0 = no global limit)."""
    if policy_value is None:
        return global_value
    return policy_value if not global_value else min(policy_value, global_value)
