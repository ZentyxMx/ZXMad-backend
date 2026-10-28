"""Automation Engine of MAD 3.0 (Bloque D): instructions that run on a cron schedule, at an interval,
by hand or from a webhook, without MADI being open.

Definitions and runs live in PostgreSQL (`automations`, `automation_runs`). A run is an ordinary goal
of the automation's owner (origin `automation`, priority `scheduled` in the model queues), so it
goes through the Safety Guard, the Policy Engine and its approvals like any other: an automation
never grants itself anything. Nothing is held in memory between runs and no model is loaded while
an automation waits.

Several processes may run the scheduler: each due automation is claimed with a conditional UPDATE
(only the process that moves `next_run_at` from the value it read wins) and the goal carries the
idempotency key `automation:<id>:<due>`, so a run is never started twice.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel
from sqlalchemy import select, update

from . import cron
from .intent import classify_rules, route
from .models import now_ms
from .store import AutomationRow, AutomationRunRow, Employee, Store

log = logging.getLogger("mad.automations")

MIN_INTERVAL_S = 60
MAX_INTERVAL_S = 31 * 86_400


class AutomationError(Exception):
    pass


class AutomationIn(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="forbid", str_strip_whitespace=True
    )

    name: str = Field(min_length=1, max_length=120)
    instruction: str = Field(min_length=1, max_length=19_000)
    kind: Literal["cron", "interval", "manual", "webhook"]
    cron: str | None = Field(default=None, max_length=120)
    interval_s: int | None = Field(default=None, ge=MIN_INTERVAL_S, le=MAX_INTERVAL_S)
    timezone: str = Field(default="UTC", max_length=64)
    mode: Literal["auto", "chat", "documents"] = "auto"
    autonomy: Literal["advisor", "assistant", "autonomous"] | None = None

    @model_validator(mode="after")
    def _schedule(self) -> AutomationIn:
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"unknown time zone: {self.timezone}") from e
        if self.kind == "cron":
            if not self.cron:
                raise ValueError("a cron automation needs `cron`")
            cron.next_after(self.cron, datetime.now(UTC), self.timezone)  # raises on a bad or impossible schedule
        if self.kind == "interval" and not self.interval_s:
            raise ValueError("an interval automation needs `intervalS`")
        return self


class AutomationPatch(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="forbid", str_strip_whitespace=True
    )

    name: str | None = Field(default=None, min_length=1, max_length=120)
    instruction: str | None = Field(default=None, min_length=1, max_length=19_000)
    cron: str | None = Field(default=None, max_length=120)
    interval_s: int | None = Field(default=None, ge=MIN_INTERVAL_S, le=MAX_INTERVAL_S)
    timezone: str | None = Field(default=None, max_length=64)
    mode: Literal["auto", "chat", "documents"] | None = None
    autonomy: Literal["advisor", "assistant", "autonomous"] | None = None


def next_run(row: AutomationRow, after_ms: int) -> int | None:
    after = datetime.fromtimestamp(after_ms / 1000, UTC)
    if row.kind == "cron" and row.cron:
        return int(cron.next_after(row.cron, after, row.timezone).timestamp() * 1000)
    if row.kind == "interval" and row.interval_s:
        return after_ms + row.interval_s * 1000
    return None  # manual and webhook automations only run when triggered


def view(row: AutomationRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "instruction": row.instruction,
        "kind": row.kind,
        "cron": row.cron,
        "intervalS": row.interval_s,
        "timezone": row.timezone,
        "mode": row.mode,
        "autonomy": row.autonomy,
        "status": row.status,
        "nextRunAt": row.next_run_at,
        "lastRunAt": row.last_run_at,
        "lastGoalId": row.last_goal_id,
        "webhook": row.kind == "webhook",
        "createdAt": row.created_at,
        "updatedAt": row.updated_at,
    }


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class AutomationEngine:
    def __init__(self, store: Store, brain: Any, *, enabled: bool, tick_s: float = 30.0, light: bool = False):
        self.store = store
        self.brain = brain
        self.enabled = enabled
        self.tick_s = tick_s
        self.light = light
        self._task: asyncio.Task[None] | None = None

    # ---- definitions ----------------------------------------------------------------------------

    def _row(self, s: Any, emp: Employee, automation_id: str) -> AutomationRow:
        row = s.get(AutomationRow, automation_id)
        if row is None or row.owner_id != emp.id or row.department_id != emp.department_id:
            raise AutomationError("automation not found")
        return row

    def create(self, emp: Employee, body: AutomationIn) -> tuple[dict[str, Any], str | None]:
        now = now_ms()
        token = f"mwh_{secrets.token_urlsafe(24)}" if body.kind == "webhook" else None
        row = AutomationRow(
            id=f"au-{uuid.uuid4().hex[:16]}",
            owner_id=emp.id,
            department_id=emp.department_id,
            name=body.name,
            instruction=body.instruction,
            mode=body.mode,
            autonomy=body.autonomy,
            kind=body.kind,
            cron=body.cron if body.kind == "cron" else None,
            interval_s=body.interval_s if body.kind == "interval" else None,
            timezone=body.timezone,
            status="active",
            webhook_hash=_token_hash(token) if token else None,
            created_at=now,
            updated_at=now,
        )
        row.next_run_at = next_run(row, now)
        with self.store.session.begin() as s:
            s.add(row)
        return view(row), token

    def list(self, emp: Employee) -> list[dict[str, Any]]:
        with self.store.session() as s:
            rows = s.scalars(
                select(AutomationRow)
                .where(AutomationRow.owner_id == emp.id, AutomationRow.department_id == emp.department_id)
                .order_by(AutomationRow.created_at.desc())
            )
            return [view(r) for r in rows]

    def get(self, emp: Employee, automation_id: str) -> dict[str, Any]:
        with self.store.session() as s:
            return view(self._row(s, emp, automation_id))

    def update(self, emp: Employee, automation_id: str, patch: AutomationPatch) -> dict[str, Any]:
        with self.store.session.begin() as s:
            row = self._row(s, emp, automation_id)
            changes = patch.model_dump(exclude_none=True)
            for key, value in changes.items():
                setattr(row, key, value)
            merged = AutomationIn(
                name=row.name, instruction=row.instruction, kind=row.kind, cron=row.cron, interval_s=row.interval_s,
                timezone=row.timezone, mode=row.mode, autonomy=row.autonomy,
            )  # fmt: skip
            del merged  # validates the result as a whole (schedule, time zone)
            row.updated_at = now_ms()
            if row.status == "active":
                row.next_run_at = next_run(row, row.updated_at)
            return view(row)

    def set_status(self, emp: Employee, automation_id: str, status: Literal["active", "paused"]) -> dict[str, Any]:
        with self.store.session.begin() as s:
            row = self._row(s, emp, automation_id)
            row.status, row.updated_at = status, now_ms()
            row.next_run_at = next_run(row, row.updated_at) if status == "active" else None
            return view(row)

    def delete(self, emp: Employee, automation_id: str) -> None:
        with self.store.session.begin() as s:
            row = self._row(s, emp, automation_id)
            s.query(AutomationRunRow).filter(AutomationRunRow.automation_id == row.id).delete()
            s.delete(row)

    def history(self, emp: Employee, automation_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self.store.session() as s:
            self._row(s, emp, automation_id)
            runs = s.scalars(
                select(AutomationRunRow)
                .where(AutomationRunRow.automation_id == automation_id)
                .order_by(AutomationRunRow.at.desc())
                .limit(limit)
            )
            out = [{"goalId": r.goal_id, "trigger": r.trigger, "at": r.at} for r in runs]
        for run in out:
            try:
                goal = self.brain.goal(emp, run["goalId"])
                run["status"], run["answer"] = goal.state, goal.answer
            except Exception:  # deleted goal: the run is still history
                run["status"], run["answer"] = "deleted", None
        return out

    # ---- runs ------------------------------------------------------------------------------------

    async def _start(self, row: AutomationRow, trigger: str, key: str) -> str:
        employee = self.store.employee(row.owner_id)
        if employee is None or not employee.active or employee.department_id != row.department_id:
            raise AutomationError("the automation's owner can no longer run it")
        mode, chat_model = route(classify_rules(row.instruction) or _general(), row.mode, self.light)
        goal_id = await self.brain.submit(
            employee,
            f"{row.instruction}\n\n(Automatización «{row.name}», disparo: {trigger})",
            [],
            row.autonomy,
            "",
            key,
            mode=mode,
            chat_model=chat_model,
            origin="automation",
        )
        now = now_ms()
        with self.store.session.begin() as s:
            s.add(
                AutomationRunRow(
                    id=f"ar-{uuid.uuid4().hex[:16]}", automation_id=row.id, goal_id=goal_id, trigger=trigger, at=now
                )
            )
            s.execute(
                update(AutomationRow).where(AutomationRow.id == row.id).values(last_run_at=now, last_goal_id=goal_id)
            )
        return goal_id

    async def run_now(self, emp: Employee, automation_id: str) -> str:
        with self.store.session() as s:
            row = self._row(s, emp, automation_id)
        return await self._start(row, "manual", f"automation:{row.id}:manual:{uuid.uuid4().hex[:8]}")

    async def trigger(self, automation_id: str, token: str) -> str:
        """The webhook: the automation's own secret, compared in constant time; nothing else."""
        with self.store.session() as s:
            row = s.get(AutomationRow, automation_id)
        if (
            row is None
            or row.kind != "webhook"
            or row.status != "active"
            or not row.webhook_hash
            or not hmac.compare_digest(row.webhook_hash, _token_hash(token))
        ):
            raise AutomationError("automation not found")
        return await self._start(row, "webhook", f"automation:{row.id}:webhook:{uuid.uuid4().hex[:8]}")

    async def tick(self, now: int | None = None) -> list[str]:
        """Starts every active automation whose time came; returns the goals it started."""
        now = now or now_ms()
        with self.store.session() as s:
            due = list(
                s.scalars(
                    select(AutomationRow)
                    .where(
                        AutomationRow.status == "active",
                        AutomationRow.next_run_at.is_not(None),
                        AutomationRow.next_run_at <= now,
                    )
                    .limit(50)
                )
            )
        started = []
        for row in due:
            planned = row.next_run_at
            following = next_run(row, now)
            with self.store.session.begin() as s:
                won = s.execute(
                    update(AutomationRow)
                    .where(AutomationRow.id == row.id, AutomationRow.next_run_at == planned)
                    .values(next_run_at=following)
                ).rowcount
            if not won:
                continue  # another process took it
            try:
                started.append(await self._start(row, "schedule", f"automation:{row.id}:{planned}"))
            except Exception:
                log.exception("automation %s could not start", row.id)
        return started

    # ---- scheduler -------------------------------------------------------------------------------

    def start(self) -> None:
        if self.enabled and self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("automation tick failed")
            await asyncio.sleep(self.tick_s)


def _general() -> Any:
    from .intent import build

    return build(["general_question"], "", "fallback")
