"""Shared state of the runs and the ports every part of the Brain uses: events, audit,
accounting, model calls, the Safety Guard helpers and the Action Gate (policy + HITL).
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .. import metrics, tracing
from ..a2a_client import RemoteAgents
from ..agent_factory import TEMPLATES, resolve_task
from ..agents import AgentControl, AgentRun, AgentRunner, Tool, ToolLoopRunner
from ..approvals import Approvals, Outcome
from ..budget import Budget, Over
from ..code.service import CodeService
from ..config import Endpoint, Settings
from ..ecc_adapter import reviewed_catalog
from ..events import EventBus
from ..governance import DepartmentPolicy
from ..guard import SafetyGuard, Verdict
from ..llm import Completion, LlmError, OpenAICompat
from ..mcp_client import McpManager, McpTool
from ..media import ObservedMedia
from ..memory import Memory
from ..models import (
    Artifact,
    Evidence,
    Goal,
    ProviderReceipt,
    Task,
    Usage,
    event,
    now_ms,
)
from ..policy import Action, ActionClass, Decision, decide
from ..rag import KnowledgeBase
from ..registry import AgentSpec, spec
from ..router import Router
from ..sandbox import Workspace
from ..skills import SkillError, resolve_skills
from ..store import Store
from ..web import WebResearch

log = logging.getLogger("mad")

MAX_RESULT_CHARS = 40_000


class GoalError(Exception):
    """A request about a goal that cannot be honoured (not found, wrong state…)."""


class Blocked(Exception):
    """A task cannot go on (Safety Guard, sandbox, repository…); it fails without a retry."""


@dataclass
class Run:
    goal: Goal
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    tasks: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    cancelled_tasks: set[str] = field(default_factory=set)
    running: bool = False
    budget_note: str = ""
    # The task that drives the goal here; `lost` once this process stops driving it (shutdown or
    # a lease taken over): from then on nothing of it is saved.
    driver: asyncio.Future[Any] | None = None
    lost: bool = False
    # Paused by the employee (MAD 3.0 C1): no new task or chat round starts until `resumed` is set.
    pause_requested: bool = False
    resumed: asyncio.Event = field(default_factory=asyncio.Event)


class BrainBase:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        kb: KnowledgeBase,
        llm: OpenAICompat,
        router: Router,
        guard: SafetyGuard,
        runner: AgentRunner,
        bus: EventBus,
        artifacts_dir: Path,
        mcp: McpManager | None = None,
        code: CodeService | None = None,
        media: ObservedMedia | None = None,
        remote: RemoteAgents | None = None,
        memory: Memory | None = None,
    ):
        self.s = settings
        self.remote = remote
        self.memory = memory
        self.mcp = mcp
        self.code = code
        self.media = media
        self.store = store
        self.kb = kb
        self.llm = llm
        self.router = router
        self.guard = guard
        self.runner = runner
        self.bus = bus
        self.workspace = Workspace(artifacts_dir, settings.max_artifact_bytes)
        # The employees' connected services (integrations.py), set by build_services; None in tests.
        self.integrations: Any = None
        self.budget = Budget(settings, store)
        self.approvals = Approvals(store, bus, settings)
        # Web pages for the research agent (web.py), only when the operator enabled them.
        self.web = (
            WebResearch(settings.research_domains)
            if settings.research_web_enabled and settings.research_domains
            else None
        )
        # Goals being driven by this process (finished ones leave; the store is the source of truth).
        self.runs: dict[str, Run] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self._agent_slots = asyncio.Semaphore(settings.agent_concurrency)
        self._supervisor: asyncio.Future[Any] | None = None
        # Strong references to running goals (asyncio only keeps weak ones).
        self._drivers: set[asyncio.Future[Any]] = set()

    # ---- helpers --------------------------------------------------------------------------

    def _emit(self, goal: Goal, ev: dict[str, Any]) -> None:
        self.bus.publish(goal.owner_id, ev)

    def _save(self, run: Run) -> None:
        if run.lost:
            return
        run.goal.updated_at = now_ms()
        self.store.save_goal(run.goal)

    def _emit_goal(self, run: Run) -> None:
        self._emit(run.goal, event("goal", goal=run.goal.summary()))

    def _set_state(self, run: Run, state: str, pause_reason: str | None = None) -> None:
        run.goal.state = state  # type: ignore[assignment]
        run.goal.pause_reason = pause_reason if state == "paused" else None
        if state in ("done", "failed", "cancelled"):
            metrics.GOALS.labels(state).inc()
        self._save(run)
        self._emit_goal(run)

    async def _hold_if_paused(self, run: Run) -> None:
        """The employee paused the goal: what was running has finished; it waits here (state `paused`,
        `pauseReason: employee`) until resumed or cancelled. The pause survives a restart."""
        if not run.pause_requested or run.cancelled.is_set():
            return
        previous = run.goal.state
        self._set_state(run, "paused", "employee")
        await self._audit_async(run, "goal", None, "paused by the employee")
        cancelled = asyncio.ensure_future(run.cancelled.wait())
        resumed = asyncio.ensure_future(run.resumed.wait())
        try:
            await asyncio.wait({cancelled, resumed}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            cancelled.cancel()
            resumed.cancel()
        run.resumed.clear()
        run.pause_requested = False
        if not run.cancelled.is_set():
            self._set_state(run, previous if previous not in ("paused", "planning") else "running")
            await self._audit_async(run, "goal", None, "resumed by the employee")

    def _emit_task(self, run: Run, task: Task) -> None:
        self._emit(run.goal, event("task", goal_id=run.goal.id, task=task.light()))

    def _log(self, run: Run, task: Task, kind: str, text: str) -> None:
        line = task.push_log(kind, text)  # type: ignore[arg-type]
        self._emit(run.goal, event("log", goal_id=run.goal.id, task_id=task.id, line=line))

    def _audit(
        self, run: Run, kind: str, task_id: str | None, detail: str, actor: str = "mad", model: str | None = None
    ) -> None:
        g = run.goal
        entry = self.store.audit(
            g.id, g.owner_id, kind, task_id, detail, actor=actor, model=model, department_id=g.department_id
        )
        self.bus.domain("mad.audit.recorded", entry)

    async def _account(
        self,
        run: Run,
        task: Task | None,
        usage: Usage,
        model: str,
        *,
        usd: float | None = None,
        provider: str = "local",
        operation: Literal["response", "image", "video"] = "response",
        artifact_id: str | None = None,
    ) -> None:
        """Adds one model call to the goal, its task, today's counters and the audit. An outside
        service bills at its own price (`usd`: Claude Code, hosted media) and is audited by its
        caller. The writes run in a worker thread and are awaited: they are durable before the
        goal goes on, and the event loop keeps serving meanwhile."""
        g = run.goal
        external = usd is not None
        cost = usd if usd is not None else self.budget.cost(model, usage)
        g.usage.add(usage)
        g.spent_usd += cost
        if task is not None:
            task.usage.add(usage)
            task.cost_usd += cost
            task.model, task.provider = model, provider
        metrics.TOKENS.labels(model, "input").inc(usage.input_tokens)
        metrics.TOKENS.labels(model, "output").inc(usage.output_tokens)
        metrics.TOKENS.labels(model, "cached").inc(usage.cache_read_tokens)
        metrics.USD.labels(model).inc(cost)
        detail = (
            None
            if external
            else f"in={usage.input_tokens} out={usage.output_tokens} cached={usage.cache_read_tokens} usd={cost:.6f}"
        )
        actor = task.agent if task else "mad"
        day_usd, entry = await asyncio.to_thread(
            self._persist_usage, g, usage, cost, task.id if task else None, actor, model, detail
        )
        receipt = ProviderReceipt(
            id=uuid.uuid4().hex,
            task_id=task.id if task else None,
            attempt=task.attempts if task else None,
            provider=provider,
            model=model,
            recorded_at=now_ms(),
            cost_usd=cost,
            usage=usage.model_copy(deep=True),
            operation=operation,
            artifact_id=artifact_id,
        )
        g.provider_receipts = [*g.provider_receipts, receipt][-500:]
        g.provider_receipts_total += 1
        self._save(run)
        self._emit(
            g,
            event(
                "cost",
                goal_id=g.id,
                spent_usd=g.spent_usd,
                budget_usd=g.budget_usd,
                day_spent_usd=day_usd,
                day_budget_usd=self.s.daily_usd_budget,
                usage=g.usage,
            ),
        )
        if entry is not None:
            self.bus.domain("mad.audit.recorded", entry)
        if task is not None and task.template_id:
            self._check_instance(task)

    def _pin_instance(self, goal: Goal, task: Task) -> None:
        if not task.template_id:
            return
        # Tightening operator limits takes effect on existing tasks; relaxing never refills them.
        if task.instance_created_at is None:
            task.instance_created_at = goal.created_at
        deadline = task.instance_created_at + self.s.team_task_ttl_s * 1_000
        task.expires_at = min(task.expires_at or deadline, deadline)
        task.token_budget = min(task.token_budget or self.s.team_task_token_budget, self.s.team_task_token_budget)
        caps = [v for v in (task.budget_usd, self.s.team_task_usd_budget) if v is not None and v > 0]
        task.budget_usd = min(caps) if caps else 0.0

    def _check_instance(self, task: Task) -> None:
        if not task.template_id:
            return
        if task.expires_at is not None and now_ms() >= task.expires_at:
            raise Blocked("INSTANCE_EXPIRED: the agent instance reached its lifetime limit")
        if task.token_budget is not None and task.usage.total >= task.token_budget:
            raise Blocked("INSTANCE_TOKEN_BUDGET: the agent instance reached its token budget")
        if task.budget_usd and task.cost_usd >= task.budget_usd:
            raise Blocked("INSTANCE_USD_BUDGET: the agent instance reached its cost budget")

    def _persist_usage(
        self, g: Goal, usage: Usage, cost: float, task_id: str | None, actor: str, model: str, detail: str | None
    ) -> tuple[float, dict[str, Any] | None]:
        """Runs in a worker thread: today's counters, then the audit entry of the call."""
        self.budget.record(g, usage, cost)
        _, day_usd = self.store.usage_today(g.owner_id)
        entry = None
        if detail is not None:
            entry = self.store.audit(
                g.id, g.owner_id, "model", task_id, detail, actor=actor, model=model, department_id=g.department_id
            )
        return day_usd, entry

    async def _audit_async(
        self, run: Run, kind: str, task_id: str | None, detail: str, actor: str = "mad", model: str | None = None
    ) -> None:
        """`_audit` for the hot paths (every tool call): the entry is written in a worker thread
        and awaited, so it is in the chain before the agent sees the tool's result."""
        g = run.goal
        entry = await asyncio.to_thread(
            self.store.audit,
            g.id,
            g.owner_id,
            kind,
            task_id,
            detail,
            actor=actor,
            model=model,
            department_id=g.department_id,
        )
        self.bus.domain("mad.audit.recorded", entry)

    def _over_budget(self, run: Run) -> Over | None:
        return self.budget.over(run.goal)

    async def _ask_budget(self, run: Run) -> bool:
        """True when the goal may spend more: within limits, or the employee approved going over.
        Department limits are hard and cannot be approved."""
        over = self._over_budget(run)
        if over is None:
            return True
        if over.hard:
            run.budget_note = f"department daily {over.unit} budget reached ({over.spent:g}/{over.budget:g})"
            await self._audit_async(run, "budget", None, run.budget_note)
            return False
        spent_tokens, budget_tokens = run.goal.usage.total, run.goal.token_budget
        if over.scope == "daily" and over.unit == "tokens":
            spent_tokens, budget_tokens = int(over.spent), int(over.budget)
        proposed = self.budget.proposed(over)
        allowed = await self._wait(
            run,
            None,
            "approval",
            {
                "kind": "tokens",
                "scope": over.scope,
                "unit": over.unit,
                "spentTokens": spent_tokens,
                "budgetTokens": budget_tokens,
                "proposedTokens": int(proposed) if over.unit == "tokens" else budget_tokens,
                "spentUsd": over.spent if over.unit == "usd" else run.goal.spent_usd,
                "budgetUsd": over.budget if over.unit == "usd" else run.goal.budget_usd,
                "proposedUsd": proposed if over.unit == "usd" else None,
                "daily": over.daily,
                "risk": "medium",
            },
            action=Action(
                kind="budget",
                cls=ActionClass.WRITE,
                actor="mad",
                target=f"{over.scope}:{over.unit}",
                summary=f"raise the {over.scope} {over.unit} budget from {over.budget:g} to {proposed:g}",
            ),
        )
        await self._audit_async(
            run, "approval", None, f"budget ({over.scope} {over.unit}): {'allowed' if allowed else 'denied'}"
        )
        if allowed:
            self.budget.raise_limit(run.goal, over)
        else:
            run.budget_note = f"{over.scope} {over.unit} budget reached"
        return bool(allowed)

    async def _wait(
        self,
        run: Run,
        task: Task | None,
        kind: str,
        payload: dict[str, Any],
        action: Action | None = None,
        ttl_s: int | None = None,
    ) -> Any:
        """Opens an approval, a question or a client call (approvals.py) and waits for the
        owner's answer, the goal's cancellation or the expiry (which counts as "no"). An open
        approval pauses the goal."""
        g = run.goal
        if task is not None and task.template_id:
            self._pin_instance(g, task)
            self._check_instance(task)
            remaining_s = max(1, ((task.expires_at or now_ms()) - now_ms()) // 1_000)
            ttl_s = min(ttl_s or self.s.approval_ttl_s, remaining_s)
        view = self.approvals.open(g, task.id if task else None, kind, payload, action, ttl_s)
        previous = g.state
        approval_kind = str(payload.get("kind", kind))
        if kind == "approval":
            self._set_state(run, "paused", "budget" if approval_kind == "tokens" else "approval")
            self._emit(g, event("approval", approval=view))
        elif kind == "client":
            self._emit(g, event("clientCall", call=view))
        else:
            self._emit(g, event("question", question=view))
        timer = metrics.Timer()
        try:
            result, outcome = await self.approvals.wait(view, kind, run.cancelled)
        except asyncio.CancelledError:
            self.store.close_pending(view["id"], "cancelled")
            closed = {"approval": "approvalClosed", "client": "clientCallClosed"}.get(kind, "questionClosed")
            self._emit(g, event(closed, id=view["id"]))
            if kind == "approval" and not run.cancelled.is_set():
                self._set_state(run, previous if previous != "paused" else "running")
            raise
        if kind == "approval":
            label = "approved" if result is True else "denied" if outcome == "decided" else outcome
            metrics.APPROVALS.labels(approval_kind, label).inc()
            metrics.APPROVAL_SECONDS.labels(approval_kind).observe(timer.seconds)
        closed = {"approval": "approvalClosed", "client": "clientCallClosed"}.get(kind, "questionClosed")
        self._emit(g, event(closed, id=view["id"]))
        if kind == "approval" and not run.cancelled.is_set():
            self._set_state(run, previous if previous != "paused" else "running")
        return result

    async def _run_agent(
        self,
        agent_spec: AgentSpec,
        prompt: str,
        endpoint: Endpoint,
        tools: list[Tool],
        timeout: float,
        *,
        run: Run | None = None,
        task: Task | None = None,
        provider: str = "local",
    ) -> AgentRun:
        """One specialist (agents.py). A process-wide limit keeps a burst of goals from flooding
        the model pool; the task's time limit starts once the agent has a slot, and cancelling
        the task stops the agent at once (model call and tool in flight)."""
        if self._agent_slots.locked():
            metrics.AGENTS_WAITING.inc()
            try:
                await self._agent_slots.acquire()
            finally:
                metrics.AGENTS_WAITING.dec()
        else:
            await self._agent_slots.acquire()
        try:
            with tracing.span("mad.agent", agent=agent_spec.id, model=endpoint.model, tools=len(tools)) as s:
                control = None
                if run is not None and task is not None and task.template_id:

                    async def before_call() -> None:
                        self._pin_instance(run.goal, task)
                        self._check_instance(task)
                        if not self._template_permitted(run.goal, task):
                            raise Blocked("agent template or skills are unavailable in this scope")
                        if not await self._ask_budget(run):
                            raise Blocked("budget reached before the next agent operation")
                        self._check_instance(task)

                    async def record(usage: Usage, model: str) -> None:
                        await self._account(run, task, usage, model, provider=provider)

                    await before_call()
                    control = AgentControl(before_call, record)
                invocation = (
                    self.runner.run(agent_spec, prompt, endpoint, tools, self.s.max_rounds, timeout, control=control)
                    if isinstance(self.runner, ToolLoopRunner)
                    else self.runner.run(agent_spec, prompt, endpoint, tools, self.s.max_rounds, timeout)
                )
                out = await asyncio.wait_for(invocation, timeout=timeout)
                tracing.set(s, input_tokens=out.usage.input_tokens, output_tokens=out.usage.output_tokens)
                return out
        finally:
            self._agent_slots.release()

    async def _gate(
        self, run: Run, task: Task, action: Action, card: dict[str, Any], *, scope: str, resume: bool = True
    ) -> Outcome:
        """The Action Gate: the one door every side effect of an agent goes through (tasks,
        tools, A2A messages, delegation, apply, push). The Policy Engine decides at run time —
        never the plan, a client or a model —, DENY never runs, ASK waits for the employee
        (bound to the action's hash; no answer = no) and the outcome is audited.

        `card` is what the approval card shows besides the action; `resume=False` leaves the
        task's state to the caller."""
        with tracing.span(
            "mad.gate", scope=scope, kind=action.kind, action_class=action.cls.value, risk=action.effective_risk.label
        ) as s:
            outcome = await self._gate_decide(run, task, action, card, scope, resume)
            tracing.set(s, outcome=outcome.value)
            return outcome

    async def _gate_decide(
        self, run: Run, task: Task, action: Action, card: dict[str, Any], scope: str, resume: bool
    ) -> Outcome:
        self._pin_instance(run.goal, task)
        self._check_instance(task)
        if not self._template_permitted(run.goal, task):
            await self._audit_async(run, "approval", task.id, "template or skills revoked or unavailable")
            return Outcome.DENIED
        decision = decide(action, run.goal.autonomy)
        metrics.POLICY.labels(scope, decision.value).inc()
        if decision == Decision.ALLOW:
            return Outcome.ALLOWED
        if decision == Decision.DENY:
            await self._audit_async(
                run, "approval", task.id, f"{action.kind} {action.target}: denied by the policy", actor="mad"
            )
            return Outcome.DENIED
        previous = task.state
        task.state = "waitingApproval"
        self._emit_task(run, task)
        allowed = await self._wait(run, task, "approval", {"risk": action.effective_risk.label, **card}, action=action)
        self._pin_instance(run.goal, task)
        self._check_instance(task)
        if not self._template_permitted(run.goal, task):
            allowed = False
        if resume:
            task.state = previous
            self._emit_task(run, task)
        outcome = Outcome.APPROVED if allowed is True else Outcome.NOT_APPROVED
        await self._audit_async(
            run,
            "approval",
            task.id,
            f"{action.kind} {action.target}: {'approved' if outcome.ok else 'not approved'} "
            f"(hash {action.hash(run.goal.id)[:16]})",
        )
        return outcome

    def _template_permitted(self, goal: Goal, task: Task) -> bool:
        if goal.workflow and not self.s.coding_workflow_enabled:
            return False
        if goal.workflow == "project-v1" and not self.s.project_architect_enabled:
            return False
        try:
            catalog, allowed = reviewed_catalog(self.s) if task.skills else ({}, [])
            resolve_skills(
                task.skills,
                task.template_id,
                resolve_task(task),
                enabled=self.s.team_skills_enabled,
                allowed=allowed,
                has_repository=bool(goal.repo),
                catalog=catalog,
            )
        except SkillError:
            return False
        if task.template_id is None:
            return True
        template = TEMPLATES.get(task.template_id)
        return bool(
            self.s.agent_factory_enabled
            and (self.s.team_writer_handoff_enabled or not any(t.repository_parent_task_id for t in goal.tasks))
            and template is not None
            and resolve_task(task) is not None
            and template.id not in self.policy(goal.department_id).disabled_agents
            and self._has_model(template.agent, goal.department_id, goal.repo, for_goal=True)
            and (not goal.repo or (self.code is not None and self.code.repo(goal.repo, goal.department_id)))
        )

    def _guard_message(self, where: str, v: Verdict) -> str:
        if v.reason in ("unavailable", "unparsable", "disabled"):
            return f"{where}: the Safety Guard could not give a verdict ({v.reason}); MAD does not continue without it"
        cats = ", ".join(v.categories) or "unsafe content"
        return f"{where}: blocked by the Safety Guard ({cats})"

    def _guard_metric(self, where: str, v: Verdict) -> None:
        metrics.GUARD.labels(where, "safe" if v.safe else v.reason).inc()

    def policy(self, department_id: str) -> DepartmentPolicy:
        return DepartmentPolicy.model_validate(self.store.department_policy(department_id))

    def kb_write_role(self, department_id: str) -> str:
        """The department may require admins for uploads; it can never loosen the global rule."""
        if self.s.kb_write_role == "admin":
            return "admin"
        return self.policy(department_id).kb_write_role or self.s.kb_write_role

    def _has_model(
        self, spec_id: str, department_id: str | None = None, repo: str | None = None, for_goal: bool = False
    ) -> bool:
        s = spec(spec_id)
        if s is None:
            return False
        if department_id is not None and spec_id in self.policy(department_id).disabled_agents:
            return False
        if s.mcp:
            return (
                bool(self.router.chain(s.model_role))
                and department_id is not None
                and bool(self._mcp_tools(department_id, s.mcp_role))
            )
        if s.remote:
            return (
                bool(self.router.chain(s.model_role))
                and department_id is not None
                and bool(self.remote is not None and self.remote.available(department_id))
            )
        if s.media:
            if not self.router.chain(s.model_role):
                return False
            if "look" in s.media:
                return bool(self.router.chain("vision"))
            return self.media is not None
        if self.router.chain(s.model_role):
            return True
        # Without its own model, the code agent can still work on a repository by delegating to
        # Claude Code or on the cloud model (when the operator allows it for that repository).
        if not s.repo or department_id is None or self.code is None or (for_goal and not repo):
            return False
        return self.code.can_delegate(department_id, repo) or self.code.can_use_cloud(department_id, repo)

    @staticmethod
    def _call_tags(agent_id: str) -> frozenset[str]:
        agent = spec(agent_id)
        return agent.call_tags if agent is not None else frozenset()

    def _mcp_tools(self, department_id: str, role: str | None = None) -> list[McpTool]:
        return self.mcp.tools_for(department_id, role) if self.mcp is not None else []

    async def _fail(self, run: Run, message: str) -> None:
        run.goal.error = message
        self._set_state(run, "failed")
        await self._audit_async(run, "goal", None, f"failed: {message}")
        self._emit_done(run)

    def _emit_done(self, run: Run) -> None:
        g = run.goal
        self._emit(
            g,
            event(
                "done",
                goal_id=g.id,
                state=g.state,
                answer=g.answer,
                verification=g.verification.dump() if g.verification else None,
                error=g.error,
            ),
        )

    def _write_artifact(self, goal: Goal, task_id: str, title: str, text: str) -> Artifact:
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60] or "documento"
        path = self.workspace.write((goal.id,), f"{slug}.md", text)
        return Artifact(
            id=f"a-{uuid.uuid4().hex}",
            task_id=task_id,
            name=path.rsplit("/", 1)[-1],
            kind="markdown",
            size=len(text.encode()),
            path=path,
            created_at=now_ms(),
        )

    def _finish_cancelled(self, run: Run) -> None:
        for t in run.goal.tasks:
            if t.state not in ("done", "failed", "cancelled"):
                t.state, t.ended_at = "cancelled", now_ms()
                self._emit_task(run, t)
        self._set_state(run, "cancelled")
        self._emit_done(run)

    async def _model(
        self, run: Run, role: str, messages: list[dict[str, Any]], task: Task | None = None, **kw: Any
    ) -> str:
        return (await self._complete(run, role, messages, task, **kw)).text

    async def _complete(
        self, run: Run, role: str, messages: list[dict[str, Any]], task: Task | None = None, **kw: Any
    ) -> Completion:
        strict = kw.pop("strict_model", False)
        ep: Endpoint = await self.router.pick(role, strict=True) if strict else await self.router.pick(role)
        timer = metrics.Timer()
        task_id = task.id if task else None
        with tracing.span("mad.model", role=role, model=ep.model, goal=run.goal.id, task=task_id) as s:
            try:
                out = await self.llm.chat(ep, messages, **kw)
            except LlmError as e:
                metrics.MODEL_ERRORS.labels(role, e.kind).inc()
                if e.kind in ("unavailable", "timeout"):
                    self.router.mark_down(ep)
                raise
            tracing.set(s, input_tokens=out.usage.input_tokens, output_tokens=out.usage.output_tokens)
        metrics.MODEL_SECONDS.labels(role, ep.model).observe(timer.seconds)
        await self._account(run, task, out.usage, ep.model)
        return out

    def _knowledge_summary(self, department_id: str) -> str:
        docs = self.store.documents_of(department_id)
        if not docs:
            return "empty (no documents uploaded); retrieval agents will find nothing"
        names = ", ".join(d.name for d in docs[:20])
        return f"{len(docs)} documents ({sum(d.chunks for d in docs)} excerpts): {names}"

    def _evidence_add(self, run: Run, task: Task, hits: list) -> list[Evidence]:
        g = run.goal
        out: list[Evidence] = []
        fresh: list[Evidence] = []
        for h in hits:
            existing = next(
                (
                    e
                    for e in g.evidence
                    if e.collection == h.collection
                    and e.source == h.source
                    and e.start_line == h.start_line
                    and e.end_line == h.end_line
                ),
                None,
            )
            if existing is None:
                excerpt = h.text if len(h.text) <= 1_200 else h.text[:1_199] + "…"
                existing = Evidence(
                    id=f"S{len(g.evidence) + 1}",
                    collection=h.collection,
                    collection_name=h.collection_name,
                    source=h.source,
                    start_line=h.start_line,
                    end_line=h.end_line,
                    heading=h.heading,
                    excerpt=excerpt,
                    task_id=task.id,
                    root="",
                    doc_id=h.doc_id,
                    trust=h.trust,
                    retrieved_at=getattr(h, "retrieved_at", None),
                )
                g.evidence.append(existing)
                fresh.append(existing)
            out.append(existing)
            if existing.id not in task.evidence:
                task.evidence.append(existing.id)
        if fresh:
            self._emit(g, event("evidence", goal_id=g.id, items=[e.dump() for e in fresh]))
            self._audit(run, "knowledge", task.id, f"{len(fresh)} new excerpts", actor=task.agent)
        return out
