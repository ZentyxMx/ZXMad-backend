"""Budget controller: tokens and USD per goal, per employee (day) and per department (day).

Goal and employee limits pause the goal and ask the employee (an approval of kind `tokens`);
department limits are hard: an employee cannot approve going over them. Before running a
plan MAD estimates its cost.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import Settings
from .governance import DepartmentPolicy, stricter
from .models import Goal, Usage
from .store import Store


@dataclass(frozen=True)
class Over:
    scope: str  # goal | daily | department
    unit: str  # tokens | usd
    spent: float
    budget: float
    hard: bool  # True: no approval can lift it

    @property
    def daily(self) -> bool:
        return self.scope == "daily"


class Budget:
    def __init__(self, settings: Settings, store: Store):
        self.s = settings
        self.store = store

    def cost(self, model: str, usage: Usage) -> float:
        price = self.s.prices.get(model)
        if price is None:
            return usage.total * self.s.usd_per_mtok / 1_000_000
        fresh_input = max(0, usage.input_tokens - usage.cache_read_tokens)
        cached = price.cached if price.cached else price.input
        return (
            fresh_input * price.input + usage.cache_read_tokens * cached + usage.output_tokens * price.output
        ) / 1_000_000

    def record(self, goal: Goal, usage: Usage, usd: float) -> None:
        self.store.add_usage(goal.owner_id, goal.department_id, usage.total, usd)

    def over(self, goal: Goal) -> Over | None:
        """The first limit the goal has reached, hard limits first. The department's policy can
        only lower the global limits."""
        s = self.s
        policy = DepartmentPolicy.model_validate(self.store.department_policy(goal.department_id))
        dept_token_budget = stricter(policy.daily_token_budget, s.department_daily_token_budget)
        dept_usd_budget = stricter(policy.daily_usd_budget, s.department_daily_usd_budget)
        employee_tokens = stricter(policy.employee_daily_token_budget, s.daily_token_budget)
        dept_tokens, dept_usd = self.store.department_usage_today(goal.department_id)
        if dept_token_budget and dept_tokens >= dept_token_budget:
            return Over("department", "tokens", dept_tokens, dept_token_budget, True)
        if dept_usd_budget and dept_usd >= dept_usd_budget:
            return Over("department", "usd", dept_usd, dept_usd_budget, True)
        if goal.usage.total >= goal.token_budget:
            return Over("goal", "tokens", goal.usage.total, goal.token_budget, False)
        if goal.budget_usd and goal.spent_usd >= goal.budget_usd:
            return Over("goal", "usd", goal.spent_usd, goal.budget_usd, False)
        day_tokens, day_usd = self.store.usage_today(goal.owner_id)
        # An approved overrun raises this goal's daily ceiling to what the card showed, no further.
        token_ceiling = max(employee_tokens, goal.daily_token_allowance)
        if day_tokens >= token_ceiling:
            return Over("daily", "tokens", day_tokens, token_ceiling, False)
        usd_ceiling = max(s.daily_usd_budget, goal.daily_usd_allowance) if s.daily_usd_budget else 0
        if usd_ceiling and day_usd >= usd_ceiling:
            return Over("daily", "usd", day_usd, usd_ceiling, False)
        return None

    def raise_limit(self, goal: Goal, over: Over) -> None:
        """Applies an approved increase: exactly the proposed limit the card showed."""
        if over.scope == "daily":
            if over.unit == "tokens":
                goal.daily_token_allowance = int(self.proposed(over))
            else:
                goal.daily_usd_allowance = self.proposed(over)
        elif over.unit == "tokens":
            goal.token_budget = self.proposed(over)
        else:
            goal.budget_usd = self.proposed(over)

    @staticmethod
    def proposed(over: Over) -> float:
        if over.unit == "tokens":
            return int(over.spent + max(over.budget, 50_000))
        return round(over.spent + max(over.budget, 1.0), 4)

    def estimate(self, tasks: int, model: str) -> tuple[int, float]:
        tokens = self.s.estimate_tokens_overhead + tasks * self.s.estimate_tokens_per_task
        half = tokens // 2
        return tokens, self.cost(model, Usage(input_tokens=half, output_tokens=tokens - half))

    def day_budget_usd(self) -> float:
        return self.s.daily_usd_budget
